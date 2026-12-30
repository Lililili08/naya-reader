// Silent YouTube test (Lily, 2026-12-30): records only. No drafts, no posts, no AI, no video or audio. Records expire after 29 days.
const KEEP = 29 * 86400;
const hex = b => [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, '0')).join('');
const topic = id => `https://www.youtube.com/xml/feeds/videos.xml?channel_id=${id}`;
const API = 'https://www.googleapis.com/youtube/v3/';

async function signed(body, header, secret) {
  const k = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-1' }, false, ['sign']);
  return header === 'sha1=' + hex(await crypto.subtle.sign('HMAC', k, body));
}

async function push(req, env) {
  const url = new URL(req.url), channels = JSON.parse(env.CHANNELS);
  if (req.method === 'GET') {          // the hub asks whether we really want this channel
    const t = url.searchParams.get('hub.topic') || '', c = url.searchParams.get('hub.challenge');
    return c && channels.some(x => t === topic(x.id)) ? new Response(c) : new Response('no', { status: 404 });
  }
  if (req.method !== 'POST') return new Response('no', { status: 405 });
  const body = await req.arrayBuffer(), now = Date.now();
  if (!await signed(body, req.headers.get('x-hub-signature') || '', env.HUB_SECRET)) return new Response('', { status: 202 });
  if (now < +env.START || now > +env.END) return new Response(null, { status: 204 });
  for (const e of new TextDecoder().decode(body).split('<entry>').slice(1)) {
    const g = r => (e.match(r) || [])[1];
    const v = g(/<yt:videoId>([\w-]+)</), c = g(/<yt:channelId>([\w-]+)</), p = g(/<published>([^<]+)</);
    if (!v || !channels.some(x => x.id === c) || now - Date.parse(p) > 86400e3) continue;    // an edit of an old video is not news
    if (await env.KV.get('n:' + v) === null) await env.KV.put('n:' + v, JSON.stringify({ c, p, got: now }), { expirationTtl: KEEP });
  }
  return new Response(null, { status: 204 });
}

async function subscribe(env, channels) {
  const out = [];
  for (const c of channels) {
    const r = await fetch('https://pubsubhubbub.appspot.com/subscribe', { method: 'POST', body: new URLSearchParams({
      'hub.callback': env.CALLBACK, 'hub.topic': topic(c.id), 'hub.verify': 'async', 'hub.mode': 'subscribe', 'hub.secret': env.HUB_SECRET, 'hub.lease_seconds': '432000' }) });
    out.push(r.status);
  }
  return out;
}

// every 15 minutes: one free API call per channel, in case a push is lost, then one call for the details of the new videos
async function sweep(env) {
  const now = Date.now(), channels = JSON.parse(env.CHANNELS);
  if (now < +env.START - 1800e3 || now > +env.END) return;
  const st = JSON.parse(await env.KV.get('state') || '{"seen":{},"subs":0}'), errors = [];
  if (now - st.subs > 86400e3) {
    const s = await subscribe(env, channels);
    st.subscribed = s; if (s.every(x => x < 300)) st.subs = now;
  }
  const fresh = [];
  for (const c of channels) {
    const r = await fetch(`${API}playlistItems?part=contentDetails&maxResults=10&fields=items/contentDetails&playlistId=${c.uploads}&key=${env.YOUTUBE_KEY}`);
    if (!r.ok) { errors.push([c.name, r.status]); continue; }
    for (const i of (await r.json()).items || []) {
      const d = i.contentDetails;
      if (st.seen[d.videoId] || !d.videoPublishedAt) continue;
      st.seen[d.videoId] = now;
      if (Date.parse(d.videoPublishedAt) >= +env.START && fresh.length < 50) fresh.push(d.videoId);
    }
  }
  const rec = { t: now, errors, videos: [] };
  if (fresh.length) {
    const r = await fetch(`${API}videos?part=snippet,liveStreamingDetails,contentDetails&id=${fresh.join(',')}&fields=items(id,snippet(publishedAt,channelTitle,title,description,liveBroadcastContent),liveStreamingDetails(scheduledStartTime,actualStartTime),contentDetails/duration)&key=${env.YOUTUBE_KEY}`);
    if (r.ok) for (const v of (await r.json()).items || []) rec.videos.push({ v: v.id, by: v.snippet.channelTitle, p: v.snippet.publishedAt, title: v.snippet.title,
      about: (v.snippet.description || '').slice(0, 500), live: v.snippet.liveBroadcastContent, start: v.liveStreamingDetails?.actualStartTime, planned: v.liveStreamingDetails?.scheduledStartTime, len: v.contentDetails?.duration });
    else { errors.push(['videos', r.status]); for (const id of fresh) delete st.seen[id]; }    // tried again next time
  }
  for (const [id, t] of Object.entries(st.seen)) if (now - t > 5 * 86400e3) delete st.seen[id];
  if (rec.videos.length || errors.length) await env.KV.put('d:' + now, JSON.stringify(rec), { expirationTtl: KEEP });
  await env.KV.put('state', JSON.stringify(st), { expirationTtl: KEEP });
}

export default { fetch: push, scheduled: (e, env) => sweep(env) };
