# Changelog

## 0.3.0 — 2026-12-06

- Default to `PURE_CHAT=true`: store all received group messages and reply only when mentioned.
- Add current-time and per-message timestamps to the pure-chat prompt.
- Add `@Serein 轮盘赌` / `@Serein 开枪` with fixed bullet slot, increasing conditional odds, and the 1/5 jam scene.
- Add random replay of text and image/sticker attachments; type probability follows stored counts.
- Store stickers in `data/media/` and expire them after `MEDIA_TTL_DAYS` (default 7).
- Add `@Serein /new` to start a fresh session.
- Add `/serein` admin commands for status, purge, silence, wake and help.
- Add official QQ rich-media sending (`msg_type=7`), OneBot image sending, and mock media tests.
- Strip QQ `<faceType=...>`/`<mface...>` markup and support unicode emoji in replies.
- Add CI, security policy and contribution guide.
- License changed from MIT to AGPL-3.0-or-later.
- Add randomized comeback lines and 60s mute for insults directed at the bot; real @ mentions use the QQ markdown text-chain format.
- Add a local read-only web dashboard for groups, recent messages, stickers and runtime status.
- Fetch public URL text mentioned in @ messages and inject it as model context.
- Read QQ Official quoted-message payloads (`message_type=103` / `ref_msg_idx`) and include the quoted text in the prompt.
- Roulette: add a 1/10 empty-chamber miracle, and delay the jam mute/judgment by `ROULETTE_JAM_DELAY_SECONDS`.
- During `/serein 闭嘴`, @ messages get a fixed “我累了，半小时后再找我吧” reply without calling the model.
- Roulette safe/empty-chamber lines are sent without a reply/@ mention.
- Maintenance windows keep QQ online, unload the model, and return the same fixed reply without model calls.

## 0.2.0

- Replace in-process MLX/Dory inference with an external llama.cpp backend.
- Add Qwen3 presets, memory budget checks and llama-server lifecycle management.
- Add QQ Official, OneBot and generic HTTP API adapters.
