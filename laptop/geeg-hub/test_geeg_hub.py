import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import geeg_hub

TOKEN = "t" * 32


class FakeLlama(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HubTest(unittest.TestCase):
    def setUp(self):
        self.ran = []
        self.llama = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
        threading.Thread(target=self.llama.serve_forever, daemon=True).start()
        llama_url = f"http://127.0.0.1:{self.llama.server_address[1]}"
        handler = geeg_hub.make_handler(TOKEN, runner=self.fake_run, llama_url=llama_url)
        self.hub = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.hub.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.hub.server_address[1]}"

    def tearDown(self):
        self.hub.shutdown()
        self.llama.shutdown()

    def fake_run(self, argv):
        self.ran.append(argv)
        return True, "ok"

    def post(self, path, payload, token=TOKEN):
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_spotify_play_runs_the_fixed_tool_with_the_song_as_one_argument(self):
        status, body = self.post("/commands", {"name": "spotify.play", "arg": "Hey Jude; del C:\\*"})
        self.assertEqual((200, True), (status, body["ok"]))
        self.assertEqual([geeg_hub.SPOTIFY_PLAY + ["Hey Jude; del C:\\*"]], self.ran)

    def test_commands_use_the_real_tools_on_this_laptop(self):
        spotify_python = r"C:\Tools\spotify-play\.venv\Scripts\python.exe"
        spotify = [spotify_python, r"C:\Tools\spotify-play\play.py"]
        movie = [sys.executable, "-I", r"C:\Tools\movie-play\movie.py"]
        self.assertEqual(spotify + ["Hey Jude"], geeg_hub.build_argv("spotify.play", "Hey Jude"))
        self.assertEqual(movie + ["play", "Up"], geeg_hub.build_argv("movie.play", "Up"))
        for word in ("pause", "resume", "stop", "skip", "back", "restart", "mute", "random", "next"):
            self.assertEqual(movie + [word], geeg_hub.build_argv("movie." + word, None))
        self.assertEqual(movie + ["volume", "40"], geeg_hub.build_argv("movie.volume", "40"))

    def test_cmd_syntax_characters_are_refused_and_ampersand_becomes_and(self):
        self.assertEqual(400, self.post("/commands", {"name": "spotify.play", "arg": "x | calc"})[0])
        self.assertEqual(200, self.post("/commands", {"name": "spotify.play", "arg": "Simon & Garfunkel"})[0])
        self.assertEqual(geeg_hub.SPOTIFY_PLAY + ["Simon and Garfunkel"], self.ran[-1])

    def test_unknown_command_is_refused_and_nothing_runs(self):
        status, body = self.post("/commands", {"name": "shell.run", "arg": "dir"})
        self.assertEqual(400, status)
        self.assertEqual([], self.ran)

    def test_wrong_token_is_refused(self):
        status, _ = self.post("/commands", {"name": "movie.pause"}, token="wrong")
        self.assertEqual(401, status)
        self.assertEqual([], self.ran)

    def test_text_that_looks_like_an_option_is_refused(self):
        status, _ = self.post("/commands", {"name": "movie.play", "arg": "--delete-all"})
        self.assertEqual(400, status)
        self.assertEqual([], self.ran)

    def test_volume_must_be_0_to_100(self):
        self.assertEqual(400, self.post("/commands", {"name": "movie.volume", "arg": "150"})[0])
        self.assertEqual(200, self.post("/commands", {"name": "movie.volume", "arg": "40"})[0])

    def test_chat_is_forwarded_to_the_local_model(self):
        status, body = self.post("/v1/chat/completions", {"messages": []})
        self.assertEqual(200, status)
        self.assertEqual("hi", body["choices"][0]["message"]["content"])

    def test_health_needs_no_token(self):
        with urllib.request.urlopen(self.url + "/health") as r:
            self.assertEqual({"service": "geeg-hub"}, json.loads(r.read()))


if __name__ == "__main__":
    unittest.main()
