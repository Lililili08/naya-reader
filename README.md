# NAYA Telegram reader
Reads public Telegram news channels (read-only) every 15 minutes and writes RSS files to `feeds/` for GWN's breaking-news desk.
Channel list: `channels.txt`. Status of each channel: `feeds/status.json`.
Each breaking post the owner approves is also offered to her as a TikTok card (`tiktok.py`); only her Approve there posts it, to @gwnchannel through Buffer (secret `BUFFER_KEY`; without it this is off). Backgrounds: `cards/tiktok/`.
