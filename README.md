# NAYA Telegram reader
Reads public Telegram news channels (read-only) every 15 minutes and writes RSS files to `feeds/` for GWN's breaking-news desk.
Channel list: `channels.txt`. Status of each channel: `feeds/status.json`.
Each breaking draft also goes to the owner at once as a TikTok card in a separate bot (`tiktok.py`, secret `TIKTOK_BOT_TOKEN`), apart from Approve in NAYA; only her Approve there posts it, to @gwnchannel through Buffer (secret `BUFFER_KEY`; without it this is off). It is posted as a 10-second still video with music. Backgrounds and music: `cards/tiktok/`. Past 15 posts in 24 hours, Approve sends her the video and its text to post by hand, and that card never goes out by itself.
