# Geeg hub (laptop)

The laptop side of Geeg, for the home network only. Standard-library Python, separate from HomeHub
(`C:\MediaServer`), which it does not touch.

- `POST /v1/chat/completions`: forwarded to llama-server on `127.0.0.1:8081` (the laptop model).
- `POST /commands`: runs one fixed command (`spotify.play`, `movie.*`), each a fixed argument list, no shell.
- `GET /health`.

Every POST needs `Authorization: Bearer <token>`. The same token goes in Geeg's Settings, as the Laptop key.

## Run (by hand, for now)

```bat
:: 1. the laptop model, local only
C:\Tools\llama.cpp\llama-server.exe -m C:\Models\<model>.gguf --host 127.0.0.1 --port 8081 -ngl 99 -c 8192
:: 2. the hub, on the home Wi-Fi address
set GEEG_HUB_TOKEN=<at least 24 random characters>
python laptop\geeg-hub\geeg_hub.py
```

Windows asks once whether to allow Python on networks: allow **Private** only.

## Remove

Stop both programs and delete this folder and the model files. Nothing else was changed.

## Tests

`python -m unittest test_geeg_hub` (no real tool is run; a fake runner records the argument lists).
