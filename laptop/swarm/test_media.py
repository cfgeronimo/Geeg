"""Media by voice through the laptop: fixed rule table, fixed argument lists, HomeHub read only."""
import subprocess
import unittest

import media


class R:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


class FakeRun:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


HOME = {"resume": [{"Name": "Alien", "ProductionYear": 1979, "UserData": {"PlaybackPositionTicks": 24_000_000_000}}],
        "latest": {"movies": [{"Name": "Dune"}, {"Name": "Heat"}]}}


class ParseTest(unittest.TestCase):
    def test_rule_table(self):
        for text, want in {
            "Hey Geeg, play the movie Alien": ("movie.play", "alien"), "watch Blade Runner on the TV": ("movie.play", "blade runner"),
            "can you pause the movie please": ("movie.pause", None), "skip ahead 90 seconds": ("movie.skip", "90 seconds"),
            "go back": ("movie.back", None), "tv volume 40": ("movie.volume", "40"), "play a random movie": ("movie.random", None),
            "next episode of Severance": ("movie.next", "severance"), "what's playing": ("movie.now", None),
            "play Redbone by Childish Gambino": ("spotify.play", "redbone childish gambino"), "play Alien": ("spotify.play", "alien"),
            "listen to Blinding Lights": ("spotify.play", "blinding lights"), "is jellyfin up": ("hub.status", None),
            "what should I watch tonight": ("hub.home", None), "what's new on the server": ("hub.home", None),
            "is jelly fin running": ("hub.status", None), "what was I watchin last night": ("hub.home", None),
            "what was i watching yesterday": ("hub.home", None), "skip ahead like five minutes": ("movie.skip", "5 minutes"),
            "go back about thirty seconds": ("movie.back", "30 seconds"), "skip twenty five seconds": ("movie.skip", "25 seconds"),
            "skip ahead a minute": ("movie.skip", "1 minute"), "rewind half a minute": ("movie.back", "30 seconds"),
            "tv volume 400": ("movie.volume", "400"),
        }.items():
            self.assertEqual(media.parse(text), want, text)

    def test_ordinary_talk_is_left_alone(self):
        for text in ("continue", "stop", "what's new", "play a game with me", "play it", "play music",
                     "write a plan to watch movies", "what is on tv tonight", "stop talking", "how do I play chess", ""):
            self.assertIsNone(media.parse(text), text)


class RunTest(unittest.TestCase):
    def media(self, run=None, fetch=None, conf=None):
        self.conf = dict(conf or {})
        return media.Media(lambda: self.conf, self.conf.update, run=run or FakeRun(), fetch=fetch or (lambda url, timeout=6: HOME), python="py")

    def test_fixed_argument_lists_and_no_shell(self):
        run = FakeRun(R(0, 'Playing "Alien" (1979) on the Apple TV, continuing at 12:34.\n'), R(0, 'Playing "Redbone - Childish Gambino" on iPhone.\n'), R(0, "ok"))
        m = self.media(run)
        r = m.run("movie.play", "alien & del C:\\Media")
        self.assertEqual((r["ok"], r["text"]), (True, 'Playing "Alien" (1979) on the Apple TV, continuing at 12:34.'))
        argv, kw = run.calls[0]
        self.assertEqual(argv, ["py", "-I", r"C:\Tools\movie-play\movie.py", "play", "alien & del C:\\Media"])      # one argument, never a shell line
        self.assertNotIn("shell", kw)
        self.assertEqual(kw["timeout"], 200)
        m.run("spotify.play", "redbone childish gambino")
        self.assertEqual(run.calls[1][0][1:], [r"C:\Tools\spotify-play\play.py", "redbone childish gambino"])
        self.assertEqual(run.calls[1][1]["timeout"], 45)
        m.run("movie.skip", "5 minutes")
        self.assertEqual(run.calls[2][0][-2:], ["skip", "5m"])

    def test_only_listed_commands_run(self):
        run = FakeRun()
        m = self.media(run)
        for cmd, arg in (("movie.delete", "alien"), ("hub.stop", None), ("spotify.play", "--login"), ("movie.volume", "900"), ("movie.play", "")):
            self.assertFalse(m.run(cmd, arg)["ok"], cmd)
        self.assertEqual(run.calls, [])
        self.assertEqual(m.run("movie.volume", "150")["text"], "TV volume goes from 0 to 100.")

    def test_failures_are_said_in_plain_words(self):
        run = FakeRun(R(1, "", "Error: Moonfin for tvOS is not connected.\n"), R(1, "", "Error: Spotify can't see your phone. Devices: none\n"),
                      subprocess.TimeoutExpired("x", 45), R(1, "", 'Error: More than one film matches "alien": Alien (1979), Aliens (1986)\n'),
                      OSError("missing"))
        m = self.media(run)
        self.assertIn("Open Moonfin", m.run("movie.play", "alien")["text"])
        self.assertIn("Open Spotify on your iPhone", m.run("spotify.play", "x")["text"])
        self.assertIn("new sign-in", m.run("spotify.play", "x")["text"])
        self.assertIn("Aliens (1986)", m.run("movie.play", "alien")["text"])
        self.assertIn("isn't installed", m.run("movie.pause")["text"])

    def test_homehub_is_only_read(self):
        urls = []

        def fetch(url, timeout=6):
            urls.append(url)
            return {"services": {"jellyfin": {"running": True}, "adguard": {"running": False}}} if url.endswith("/api/status") else HOME
        m = self.media(fetch=fetch)
        self.assertEqual(m.run("hub.status")["text"], "HomeHub is up. Jellyfin is running, AdGuard is not running.")
        self.assertEqual(m.run("hub.home")["text"], "You were watching Alien (40 min in). New on the server: Dune, Heat.")
        self.assertEqual(urls, ["http://127.0.0.1:8080/api/status", "http://127.0.0.1:8080/api/jellyfin/home"])

        def down(url, timeout=6):
            raise OSError("refused")
        self.assertEqual(self.media(fetch=down).run("hub.status")["text"], "The media server isn't running on the laptop.")

    def test_suggestion_and_its_switch(self):
        m = self.media()
        self.assertIn("You're 40 min into Alien", m.suggest())
        m.set({"suggest": False})
        self.assertEqual(m.suggest(), "")
        self.assertEqual(self.media(conf={"on": False}).run("movie.pause")["text"], "Media control is switched off in Settings.")



class HomeHubShape(unittest.TestCase):
    def test_an_episode_is_named_with_its_show(self):
        data = {"ok": True, "continue": [{"id": "1", "name": "Pilot", "subtitle": "Some Show", "year": 2020, "type": "Episode", "played": 0.4, "image": "/x"},
                                         {"id": "2", "name": "A Film", "subtitle": "2019", "year": 2019, "type": "Movie", "played": 0.1, "image": "/y"}],
                "recent": []}
        m = media.Media(lambda: {}, lambda d: None, fetch=lambda url: data)
        ok, text = m.hub_home()
        self.assertTrue(ok)
        self.assertIn("Some Show: Pilot", text)
        self.assertIn("A Film", text)
        self.assertNotIn("2019: A Film", text)

if __name__ == "__main__":
    unittest.main()
