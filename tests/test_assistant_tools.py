import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from kitty_tab_monitor import assistant, assistant_tools
from kitty_tab_monitor.assistant import ask_model, run_tool, tool_names
from kitty_tab_monitor.assistant_tools import (
    PageServer, check_public, find_atem, html_text, page_name, read_page, search,
)
from kitty_tab_monitor.config import Config


class LocalServer:
    """A real HTTP server on 127.0.0.1 answering from {path: (status, content type, body, headers)}."""

    def __init__(self, test, routes):
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                server.requests.append(self.path)
                status, kind, body, headers = routes.get(self.path.split("?")[0], (404, "text/plain", b"", {}))
                self.send_response(status)
                self.send_header("Content-Type", kind)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        test.addCleanup(self.httpd.server_close)
        test.addCleanup(self.httpd.shutdown)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"


SEARXNG_REPLY = {
    "query": "kitty soft wrap",
    "answers": [{"answer": "kitty wraps long lines at the window edge"}],
    "results": [{"title": f"Result {n}", "url": f"https://example.org/{n}",
                 "content": "  snippet\n text  " + "x" * 400} for n in range(12)],
    "unresponsive_engines": [],
}


class SearchTests(unittest.TestCase):
    def test_reads_searxng_json_as_compact_results(self):
        server = LocalServer(self, {"/search": (200, "application/json", json.dumps(SEARXNG_REPLY).encode(), {})})
        text = search(server.url + "/", "kitty soft wrap")
        self.assertIn("q=kitty+soft+wrap", server.requests[0])
        self.assertIn("format=json", server.requests[0])
        self.assertTrue(text.startswith("Answer: kitty wraps long lines at the window edge\n1. Result 0\n"
                                        "   https://example.org/0\n   snippet text xxx"))
        self.assertIn("8. Result 7", text)
        self.assertNotIn("Result 8", text)
        self.assertLess(max(map(len, text.splitlines())), 320)

    def test_encyclopedia_summaries_come_before_results(self):
        box = {"infobox": "Python (programming language)", "title": "", "url": None,
               "id": "https://en.wikipedia.org/wiki/Python_(programming_language)",
               "content": "Python is a high-level programming language. " * 10}
        reply = {"results": SEARXNG_REPLY["results"][:1], "infoboxes": [box, {"infobox": "empty", "content": ""}],
                 "answers": [{"answer": "Python is a high-level", "url": box["id"]}, {"answer": "Other", "url": None}]}
        server = LocalServer(self, {"/search": (200, "application/json", json.dumps(reply).encode(), {})})
        lines = search(server.url, "python").splitlines()
        self.assertEqual(lines.pop(0), "Answer: Other")
        self.assertEqual(lines[:2], ["Summary: Python (programming language)",
                                     "   https://en.wikipedia.org/wiki/Python_(programming_language)"])
        self.assertTrue(lines[2].startswith("   Python is a high-level") and len(lines[2]) <= 303)
        self.assertEqual(lines[3], "1. Result 0")

        reply = {"infoboxes": [{"infobox": "No link", "url": "", "content": "Short text"}], "answers": [{"answer": "Kept"}]}
        server = LocalServer(self, {"/search": (200, "application/json", json.dumps(reply).encode(), {})})
        self.assertEqual(search(server.url, "q"), "Answer: Kept\nSummary: No link\n   Short text")

    def test_an_empty_search_names_the_engines_that_failed(self):
        reply = {"results": [], "unresponsive_engines": [["google", "CAPTCHA"], ["bing", "timeout"]]}
        server = LocalServer(self, {"/search": (200, "application/json", json.dumps(reply).encode(), {})})
        self.assertEqual(search(server.url, "q"), "No results. Engines that failed: google (CAPTCHA), bing (timeout).")


class ReadPageTests(unittest.TestCase):
    def test_only_public_http_addresses_can_be_read(self):
        for url in ("http://127.0.0.1/", "http://localhost:8080/x", "http://10.0.0.1/", "http://[::1]/",
                    "http://169.254.169.254/latest/meta-data", "http://192.168.1.1/", "file:///etc/passwd",
                    "ftp://example.org/", "https:///no-host"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                check_public(url)
        check_public("https://93.184.216.34/")
        with self.assertRaises(ValueError):
            assistant_tools._PublicRedirects().redirect_request(
                urllib.request.Request("https://93.184.216.34/"), None, 302, "Found", {}, "http://127.0.0.1/admin")

    def test_html_becomes_plain_text_without_scripts_or_navigation(self):
        html = ("<html><head><title>T</title><style>p{}</style></head><body><nav>Home | Docs</nav>"
                "<h1>Install</h1><p>Run <code>make</code> &amp; wait.</p><script>evil()</script>"
                "<ul><li>one</li><li>two</li></ul><footer>legal</footer></body></html>")
        self.assertEqual(html_text(html), "Install\nRun make & wait.\none\ntwo")

    def test_reads_text_and_refuses_binary_content(self):
        page = b"<p>" + b"word " * 4000 + b"</p>"
        server = LocalServer(self, {
            "/doc": (200, "text/html; charset=utf-8", page, {}),
            "/file.pdf": (200, "application/pdf", b"%PDF", {}),
            "/moved": (302, "text/plain", b"", {"Location": "/doc"}),
        })
        with patch.object(assistant_tools, "check_public"):
            text = read_page(server.url + "/moved")
            self.assertEqual(read_page(server.url + "/file.pdf"), "Cannot read application/pdf content.")
        self.assertTrue(text.startswith(f"Page: {server.url}/doc\n\nword word"))
        self.assertTrue(text.endswith("[the rest of the page is cut off]"))


class FakeAtem:
    """An `atem` stand-in that records its arguments and answers like atem 0.12."""

    def __init__(self, test):
        self.directory = Path(tempfile.mkdtemp())
        test.addCleanup(lambda: __import__("shutil").rmtree(self.directory, ignore_errors=True))
        self.log, self.state = self.directory / "calls", self.directory / "running"
        self.path = self.directory / "atem"
        self.path.write_text(f"""#!/bin/sh
echo "$*" >> '{self.log}'
case "$1 $2" in
  "serv files") touch '{self.state}'
    printf 'atem serv files\\n  DIR:          %s\\n  Local:        https://localhost:5555/?t=TOKEN\\n'
    printf '  Ngrok:        https://public.ngrok-free.dev/?t=TOKEN\\n  ID:           files-5555\\n  PID:          42\\n' ;;
  "serv list") if [ -f '{self.state}' ]; then
    echo '  #  ID           PID   PORT  STATUS   URL'
    echo '  1  files-5555   42    5555  running  https://localhost:5555/?t=TOKEN'
  else echo 'No running servers.'; fi ;;
  "serv kill") rm -f '{self.state}'; echo "Killed server '$3'" ;;
esac
""")
        self.path.chmod(self.path.stat().st_mode | stat.S_IEXEC)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


class PageServerTests(unittest.TestCase):
    def test_pages_open_through_one_atem_server_that_stops_with_the_pane(self):
        atem = FakeAtem(self)
        opened = []
        pages_dir = Path(tempfile.mkdtemp()) / "pages" / "monitor-7"
        self.addCleanup(lambda: __import__("shutil").rmtree(pages_dir.parent.parent, ignore_errors=True))
        pages = PageServer(str(atem.path), pages_dir, open_url=opened.append)
        for name, content in (("Build Report.md", "# Report"), ("notes.html", "<p>x</p>")):
            pages.open(pages.save(name, content))
        self.assertEqual(opened, ["https://localhost:5555/Build-Report.md?t=TOKEN",
                                  "https://localhost:5555/notes.html?t=TOKEN"])
        self.assertEqual((pages_dir / "Build-Report.md").read_text(), "# Report")
        self.assertEqual(stat.S_IMODE((pages_dir / "notes.html").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(pages_dir.stat().st_mode), 0o700)
        pages.stop()
        start = f"serv files {pages_dir} --background --no-browser"
        self.assertEqual(atem.calls(), [start, "serv list", "serv kill files-5555"])
        pages.open(pages.save("again.md", "x"))   # a page after the stop starts a new server
        self.assertEqual(atem.calls()[3:], [start])

    def test_page_names_stay_inside_the_folder(self):
        self.assertEqual(page_name("../../etc/passwd"), "passwd.md")
        self.assertEqual(page_name("run.sh"), "run.md")
        self.assertEqual(page_name("Report.HTML"), "Report.html")
        self.assertEqual(page_name(""), "page.md")
        self.assertEqual(page_name("..."), "page.md")

    def test_finds_atem_from_the_setting_or_known_places(self):
        atem = FakeAtem(self)
        self.assertEqual(find_atem(str(atem.path)), str(atem.path))
        self.assertEqual(find_atem(str(atem.directory / "missing")), "")
        with patch.object(assistant_tools.shutil, "which", return_value=None), \
                patch.object(assistant_tools, "_ATEM_DIRS", (str(atem.directory),)):
            self.assertEqual(find_atem(), str(atem.path))


def tool_call(name, arguments, call_id="call_1"):
    return {"id": call_id, "name": name, "arguments": json.dumps(arguments)}


class ToolLoopTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(assistant_api_key="synthetic", assistant_search_url="http://searx.lan:8888")
        no_pause = patch.object(assistant, "RETRY_PAUSE_SECONDS", 0)
        no_pause.start()
        self.addCleanup(no_pause.stop)

    def test_searches_then_answers_with_the_results(self):
        bodies, notes, streamed = [], [], []

        def model(_endpoint, body, on_text, timeout, tool_calls):
            bodies.append(json.loads(json.dumps(body)))
            if len(bodies) == 1:
                on_text("Checking. ")
                tool_calls.append(tool_call("web_search", {"query": "kitty  soft wrap"}))
                return "Checking. ", None
            on_text("Answer.")
            return "Answer.", None

        with patch.object(assistant, "_post_stream", side_effect=model), \
                patch.object(assistant, "search", return_value="1. Result") as searched:
            answer = ask_model(self.cfg, [{"role": "user", "content": "q"}], on_text=streamed.append,
                               notify=notes.append)
        self.assertEqual(answer, ("Answer.", None))
        searched.assert_called_once_with("http://searx.lan:8888", "kitty soft wrap")
        self.assertEqual(notes, ["Searching the web: kitty soft wrap"])
        self.assertEqual(streamed, ["Checking. ", "Answer."])
        self.assertEqual([t["function"]["name"] for t in bodies[0]["tools"]], ["web_search", "read_page"])
        follow_up = bodies[1]["messages"]
        self.assertEqual(follow_up[1]["tool_calls"][0]["function"]["name"], "web_search")
        self.assertEqual(follow_up[2], {"role": "tool", "tool_call_id": "call_1", "content": "1. Result"})

    def test_the_last_round_must_answer(self):
        bodies = []

        def model(_endpoint, body, on_text, timeout, tool_calls):
            bodies.append(body)
            if body.get("tool_choice") == "none":
                return "Best effort.", None
            tool_calls.append({"id": "", "name": "web_search", "arguments": '{"query": "again"}'})
            return "", None

        with patch.object(assistant, "_post_stream", side_effect=model), \
                patch.object(assistant, "search", return_value="nothing"):
            self.assertEqual(ask_model(self.cfg, []), ("Best effort.", None))
        self.assertEqual(len(bodies), assistant._TOOL_ROUNDS)
        self.assertEqual(bodies[-2]["messages"][-1]["tool_call_id"], f"call_{assistant._TOOL_ROUNDS - 2}_0")

    def test_without_search_or_atem_no_tools_are_offered(self):
        bodies = []

        def model(_endpoint, body, on_text, timeout, tool_calls):
            bodies.append(body)
            return "Plain.", None

        self.cfg.assistant_search_url = ""
        with patch.object(assistant, "_post_stream", side_effect=model):
            self.assertEqual(ask_model(self.cfg, []), ("Plain.", None))
        self.assertNotIn("tools", bodies[0])
        self.assertEqual(tool_names(self.cfg, None), ())
        self.assertEqual(tool_names(self.cfg, object()), ("show_page",))

    def test_stopping_runs_no_more_tools_or_requests(self):
        def model(_endpoint, body, on_text, timeout, tool_calls):
            tool_calls.extend([tool_call("web_search", {"query": "one"}, "a"),
                               tool_call("web_search", {"query": "two"}, "b")])
            return "", None

        with patch.object(assistant, "_post_stream", side_effect=model) as post, \
                patch.object(assistant, "search") as searched:
            self.assertEqual(ask_model(self.cfg, [], stopped=lambda: searched.called), (None, None))
            searched.assert_called_once_with("http://searx.lan:8888", "one")
            post.assert_called_once()
            searched.reset_mock()
            post.reset_mock()
            done = iter([False, False, True])   # stopped while the last tool ran
            ask_model(self.cfg, [], stopped=lambda: next(done))
            self.assertEqual(searched.call_count, 2)
            post.assert_called_once()

    def test_tools_refuse_secrets_and_unavailable_tools(self):
        with patch.object(assistant, "search") as searched, patch.object(assistant, "read_page") as read:
            self.assertTrue(run_tool(self.cfg, tool_call("web_search", {"query": "fix sk-abcdefghijklmnop1234"}))
                            .startswith("Refused"))
            self.assertTrue(run_tool(self.cfg, tool_call("read_page", {"url": "https://x.org/?token=ghp_abcdefghijklmnopqrstuvwxyz12"}))
                            .startswith("Refused"))
            self.assertEqual(run_tool(self.cfg, tool_call("show_page", {"name": "a", "content": "b"})),
                             "Error: show_page is not available.")
            self.assertEqual(run_tool(self.cfg, {"id": "1", "name": "web_search", "arguments": "{oops"}),
                             "Error: the arguments were not valid JSON.")
        searched.assert_not_called()
        read.assert_not_called()

    def test_failures_reach_the_model_and_the_pane(self):
        notes = []
        with patch.object(assistant, "search", side_effect=OSError("connection refused")), \
                patch.object(assistant, "read_page", side_effect=ValueError("only public pages can be read")):
            self.assertEqual(run_tool(self.cfg, tool_call("web_search", {"query": "q"}), notify=notes.append),
                             "Search failed: connection refused")
            self.assertEqual(run_tool(self.cfg, tool_call("read_page", {"url": "http://10.0.0.1/"}),
                                      notify=notes.append),
                             "Cannot read the page: only public pages can be read")
        self.assertEqual(notes, ["Searching the web: q", "Search failed: connection refused",
                                 "Reading http://10.0.0.1/"])

    def page_server(self, atem=""):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(home, ignore_errors=True))
        fake_home = patch.dict(os.environ, {"HOME": str(home)})
        fake_home.start()
        self.addCleanup(fake_home.stop)
        opened = []
        return PageServer(atem, home / "pages", open_url=opened.append), opened

    def show(self, pages, name, content="# x"):
        notes = []
        result = run_tool(self.cfg, tool_call("show_page", {"name": name, "content": content}),
                          notify=notes.append, pages=pages)
        return result, notes

    def test_show_page_opens_redacted_content_through_atem(self):
        pages, opened = self.page_server(str(FakeAtem(self).path))
        result, notes = self.show(pages, "report", "key sk-abcdefghijklmnop1234")
        self.assertEqual(result, "Opened report.md in the user's browser.")
        self.assertEqual(notes, ["Opened report.md in the browser"])
        self.assertEqual(opened, ["https://localhost:5555/report.md?t=TOKEN"])
        self.assertNotIn("sk-abcdefghijklmnop1234", (pages.directory / "report.md").read_text())

    def test_without_atem_the_pane_shows_where_the_page_is_and_how_to_open_pages(self):
        pages, opened = self.page_server()
        first, first_notes = self.show(pages, "one")
        _, second_notes = self.show(pages, "two")
        self.assertEqual(first_notes, ["Saved the page to ~/pages/one.md",
                                       "Install atem to open pages in your browser: npm install -g @agora-build/atem"])
        self.assertEqual(second_notes, ["Saved the page to ~/pages/two.md"])   # the install line shows once
        self.assertTrue(first.startswith("Saved one.md. It was not opened in the browser"))
        self.assertNotIn("~/", first)   # the model never gets the user's paths
        self.assertEqual((pages.directory / "two.md").read_text(), "# x")
        self.assertEqual(opened, [])

    def test_a_failing_atem_still_saves_the_page_and_says_where(self):
        broken = FakeAtem(self)
        broken.path.write_text("#!/bin/sh\necho 'not configured' >&2\nexit 1\n")
        pages, opened = self.page_server(str(broken.path))
        result, notes = self.show(pages, "one")
        self.assertEqual(result, "Saved one.md, but could not open it: not configured")
        self.assertEqual(notes, ["Could not open the page: not configured. It is saved at ~/pages/one.md"])
        self.assertTrue((pages.directory / "one.md").exists())

    def test_a_page_that_cannot_be_saved_says_so(self):
        pages, _ = self.page_server()
        pages.directory.write_text("a file where the folder should be")
        result, notes = self.show(pages, "one")
        self.assertTrue(result.startswith("Could not save the page: "), result)
        self.assertEqual(notes, [result])


if __name__ == "__main__":
    unittest.main()
