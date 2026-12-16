# 🛠️ Setting up the Geeg bot (cfg, once)
The laptop posts and reads Discord through **its own bot**. It only talks out to Discord, so nothing on the home network is opened.

## 1. Make the bot
1. Open the **[Discord developer portal](https://discord.com/developers/applications)** → **New Application** → name it `Geeg`.
2. **Bot** tab → **Reset Token** → copy it (keep it secret).
3. Same tab → **Privileged Gateway Intents** → switch on **Message Content** (so it can read #steer).
4. **OAuth2 → URL Generator** → scope `bot`, permissions **Manage Channels, View Channels, Send Messages, Embed Links, Read Message History, Manage Messages** → open the link and add the bot to the server.

## 2. Give the laptop the token
Save the token in `C:\Geeg\discord.json` on the laptop (`discord.json.txt` or plain text is fine too). That's all it needs: the bridge works out **your** Discord id (the owner of the bot's application) and the **server** (the only one the bot is in), and tidies the file into JSON.
-# Optional extras: `"guild_id"` if the bot is in more than one server, `"show_n30_text": true` to show the N30's request text, `"private": false` to open the category to the server.

## 3. Start it
```
python  C:\projects\Geeg-laptop\laptop\swarm\discord_bridge.py setup
pythonw C:\projects\Geeg-laptop\laptop\swarm\discord_bridge.py run
python  C:\projects\Geeg-laptop\laptop\swarm\discord_bridge.py docs
```
`setup` makes the **🤖 GEEG** category (private to cfg and the bot) and its channels. It only adds; it never changes other channels, so the PogoBox side is untouched.

## 4. GitHub news in <#geeg-dev> (optional)
Channel settings → **Integrations → Webhooks → New Webhook** in <#geeg-dev>, copy its URL, then on GitHub: **[repo settings → Webhooks](https://github.com/cfgeronimo/geeg/settings/hooks)** → Add webhook with the URL **plus `/github`** at the end, content type `application/json`, events: pushes and pull requests.
