"""Regressions against the real HTTP server entrypoint, on an OS port."""

import http.client
import importlib.util
import re
import socket
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock


class ServerConnectionsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.root = Path(self.temp.name)
        (root / "dev").mkdir()
        (root / "dev" / "example.md").write_text(
            "# Connection test\n\n```mermaid\ngraph LR\nA --> B\n```\n",
            encoding="utf-8",
        )
        spec = importlib.util.spec_from_file_location(
            "mdurl_server", Path(__file__).with_name("server.py")
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.ROOT, module.HOST, module.PORT = root, "127.0.0.1", 0
        self.accepted = threading.Event()
        accepted = self.accepted

        class ObservedHandler(module.Handler):
            def setup(self):
                super().setup()
                accepted.set()

        module.Handler = ObservedHandler
        ready = threading.Event()
        serve_forever = socketserver.BaseServer.serve_forever

        def serve(instance):
            self.server = instance
            ready.set()
            serve_forever(instance, poll_interval=0.01)

        with mock.patch.object(socketserver.BaseServer, "serve_forever", serve):
            self.thread = threading.Thread(target=module.main, daemon=True)
            self.thread.start()
            self.assertTrue(ready.wait(3), "server did not start")
        self.addCleanup(self.stop_server)
        self.address = self.server.server_address

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive(), "server did not stop")

    def connect_idle(self):
        client = socket.create_connection(self.address, timeout=12)
        self.addCleanup(client.close)
        self.assertTrue(self.accepted.wait(3), "idle connection was not accepted")
        return client

    # @test-id: tst_agent_unit_mdurl_001
    # @scenario: scn_mdurl_connections_001
    # @covers: markdown-server/server.py::main
    # @deterministic: yes; accepted-socket event, OS-assigned port, bounded reads
    # @fixtures: temporary Markdown document; no external services
    def test_tst_agent_unit_mdurl_001_idle_connection_does_not_block_pages(self):
        self.connect_idle()
        for path, expected in (
            ("/dev/example", '<div class="mermaid">'),
            ("/", 'href="/dev/example"'),
        ):
            with self.subTest(path=path):
                connection = http.client.HTTPConnection(*self.address, timeout=1)
                try:
                    connection.request("GET", path)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn(expected, response.read().decode("utf-8"))
                except TimeoutError:
                    self.fail("an accepted idle connection blocked a complete HTTP request")
                finally:
                    connection.close()

    # @test-id: tst_agent_unit_mdurl_002
    # @scenario: scn_mdurl_connections_002
    # @covers: markdown-server/server.py::Handler
    # @deterministic: yes; accepted-socket event, bounded 12-second read
    # @fixtures: temporary document root; no external services
    def test_tst_agent_unit_mdurl_002_idle_connection_is_closed(self):
        client = self.connect_idle()
        try:
            self.assertEqual(client.recv(1), b"", "idle connection was not closed")
        except TimeoutError:
            self.fail("server kept an idle connection open for more than 12 seconds")

    def served_page(self, slug="example"):
        connection = http.client.HTTPConnection(*self.address, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", f"/dev/{slug}")
        return connection.getresponse().read().decode("utf-8")

    # @test-id: tst_agent_unit_mdurl_003
    # @scenario: scn_mdurl_phone_001
    # @covers: markdown-server/server.py::CSS
    # @deterministic: yes; served stylesheet only
    # @fixtures: temporary Markdown document; no external services
    def test_tst_agent_unit_mdurl_003_phone_column_overrides_the_desktop_one(self):
        css = self.served_page()
        desktop = re.search(r"([^{}]*)\{[^{}]*max-width: 1400px", css).group(1)
        phone = css.split("@media (max-width: 640px) {", 1)[1]
        column = re.search(r"([^{}]*)\{[^{}]*width: 100% !important", phone)
        self.assertIsNotNone(column, "the phone layout does not set a full-width column")
        # Both rules are !important, so the phone one needs the strongest desktop selector.
        strongest = "html body article#grip-content.markdown-body"
        self.assertIn(strongest, desktop)
        self.assertEqual(column.group(1).strip(), strongest)

    # @test-id: tst_agent_unit_mdurl_004
    # @scenario: scn_mdurl_phone_002
    # @covers: markdown-server/server.py::PAGE
    # @deterministic: yes; served head only
    # @fixtures: temporary Markdown document; no external services
    def test_tst_agent_unit_mdurl_004_page_opts_out_of_night_mode_recolouring(self):
        head = self.served_page().split("</head>", 1)[0]
        self.assertIn('<meta name="darkreader-lock">', head)
        self.assertIn('<meta name="color-scheme" content="dark">', head)

    # @test-id: tst_agent_unit_mdurl_005
    # @scenario: scn_mdurl_lists_001
    # @covers: markdown-server/server.py::render_markdown
    # @deterministic: yes; served document body only
    # @fixtures: temporary Markdown document; no external services
    def test_tst_agent_unit_mdurl_005_list_right_under_text_is_a_list(self):
        (self.root / "dev" / "lists.md").write_text(
            "They differ in two ways:\n- **First:** one\n- second\n\n"
            "Steps:\n1. start\n2. finish\n\n"
            "````\nkept as typed:\n```python\nexample:\n- not a list\n```\n````\n",
            encoding="utf-8",
        )
        body = self.served_page("lists").split("<article", 1)[1]
        self.assertIn("<p>They differ in two ways:</p>", body)
        self.assertIn("<li><strong>First:</strong> one</li>", body)
        self.assertIn("<li>second</li>", body)
        self.assertIn("<li>start</li>", body)
        self.assertIn("<li>finish</li>", body)
        self.assertIn("example:\n- not a list", body)
        self.assertEqual(body.count("<li>"), 4)

    # @test-id: tst_agent_unit_mdurl_006
    # @scenario: scn_mdurl_lists_002
    # @covers: markdown-server/server.py::render_markdown
    # @deterministic: yes; served document body only
    # @fixtures: temporary Markdown document; no external services
    def test_tst_agent_unit_mdurl_006_two_space_sublists_nest_as_on_github(self):
        (self.root / "dev" / "nested.md").write_text(
            "- **Parent:** one\n  - child\n    - grandchild\n\n  A paragraph of the parent.\n- next\n\n"
            "1. **Case A:** first\n   - `10:05` detail\n2. second\n",
            encoding="utf-8",
        )
        body = self.served_page("nested").split("<article", 1)[1]
        # Compare the list structure only: GitHub itself wraps the items of the loose first list in <p>.
        flat = re.sub(r"\s+|</?p>", "", body)
        self.assertIn(
            "<ul><li><strong>Parent:</strong>one<ul><li>child<ul><li>grandchild</li></ul></li></ul>"
            "Aparagraphoftheparent.</li><li>next</li></ul>",
            flat,
        )
        self.assertIn("<ol><li><strong>CaseA:</strong>first<ul><li><code>10:05</code>detail</li></ul></li><li>second</li></ol>", flat)

    # @test-id: tst_agent_unit_mdurl_007
    # @scenario: scn_mdurl_lists_003
    # @covers: markdown-server/server.py::render_markdown
    # @deterministic: yes; served document body only
    # @fixtures: temporary Markdown document; no external services
    def test_tst_agent_unit_mdurl_007_markdown_inside_details_is_rendered(self):
        (self.root / "dev" / "details.md").write_text(
            "<details>\n<summary>Verification scenarios</summary>\n\n- Step 1 `build`\n- Step 2\n\n</details>\n\n"
            "```html\n<details>\n- kept as typed\n```\n",
            encoding="utf-8",
        )
        body = self.served_page("details").split("<article", 1)[1]
        flat = re.sub(r"\s+", "", body)
        self.assertIn("<summary>Verificationscenarios</summary><ul><li>Step1<code>build</code></li><li>Step2</li></ul></details>", flat)
        code = body.split("<pre", 1)[1].split("</pre>", 1)[0]
        self.assertIn("- kept as typed", code)
        self.assertNotIn("markdown", code)


if __name__ == "__main__":
    unittest.main()
