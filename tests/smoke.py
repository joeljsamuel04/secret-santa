"""Exercise the public PHP pages using disposable local state and SMTP."""
import email
from email import policy
from http.cookiejar import CookieJar
from pathlib import Path
import json
import re
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SMTP(socketserver.StreamRequestHandler):
    """Accept mail locally and reject one address on its first attempt."""

    def handle(self):
        self.reply(b"220 localhost test SMTP")
        recipient = b""
        for line in self.rfile:
            command = line.strip()
            if command.startswith(b"EHLO"):
                self.reply(b"250 localhost")
            elif command.startswith(b"MAIL FROM:"):
                self.reply(b"250 OK")
            elif command.startswith(b"RCPT TO:"):
                recipient = command.split(b"<", 1)[1].split(b">", 1)[0]
                if recipient == b"bob@example.test" and not self.server.rejected_bob:
                    self.server.rejected_bob = True
                    self.reply(b"550 Test rejection")
                else:
                    self.reply(b"250 OK")
            elif command == b"DATA":
                self.reply(b"354 Send message")
                message = []
                for part in self.rfile:
                    if part in (b".\r\n", b".\n"):
                        break
                    message.append(part[1:] if part.startswith(b"..") else part)
                self.server.messages.append((recipient, b"".join(message)))
                self.reply(b"250 Accepted")
            elif command == b"QUIT":
                self.reply(b"221 Goodbye")
                return
            else:
                self.reply(b"250 OK")

    def reply(self, message):
        self.wfile.write(message + b"\r\n")


def request(browser, base, path, expected=200, **fields):
    data = urllib.parse.urlencode(fields).encode() if fields else None
    try:
        response = browser.open(base + path, data, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        page = response.read().decode()
        assert response.code == expected, (path, response.code, expected, page[:500])
        return page, response.headers


def hidden(page, name):
    return re.search(r'name="' + name + r'" value="([^"]+)"', page).group(1)


def stored(project):
    return json.loads((project / "var" / "event.json").read_text())


def run_flow(base, project, password, smtp):
    jar = CookieJar()
    admin = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPCookieProcessor(jar))
    guest = urllib.request.build_opener(NoRedirect())

    for page in ("setup.php", "admin.php", "departments.php", "reveal.php"):
        assert request(guest, base, page, 303)[1]["Location"] == "index.php"
    request(guest, base, "var/admin.json", 404)
    request(guest, base, "config.local.php", 404)
    request(guest, base, "vendor/phpmailer/src/PHPMailer.php", 404)
    request(guest, base, "individual.php?t=invalid", 404)
    request(guest, base, "logout.php", 405)

    page, headers = request(admin, base, "index.php")
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert "HttpOnly" in headers["Set-Cookie"]
    assert "SameSite=Lax" in headers["Set-Cookie"]
    initial_session = next(iter(jar)).value
    token = hidden(page, "csrf")
    request(admin, base, "index.php", 403, csrf="wrong", username="admin", password=password)
    request(admin, base, "index.php", 401, csrf=token, username="admin", password="wrong")
    assert request(admin, base, "index.php", 303, csrf=token, username="admin", password=password)[1]["Location"] == "setup.php"
    assert next(iter(jar)).value != initial_session
    token = hidden(request(admin, base, "setup.php")[0], "csrf")
    post = lambda path, status=303, **fields: request(admin, base, path, status, csrf=token, **fields)

    post("reveal.php", 422, action="generate")
    post("setup.php", 422, name="Class exchange", theme="", budget="12.34", participating="no")
    post("setup.php", 422, name="Class exchange", theme="winter", budget="12.345", participating="no")
    post("setup.php", name="Class <291>", theme="Winter Wonderland", participating="no", budget="12.34", rules="Keep it secret.\nExchange on Friday.")
    assert stored(project)["event"]["budget_cents"] == 1234
    post("reveal.php", 422, action="generate")

    post("departments.php", action="save_department", name="Engineering")
    post("departments.php", 422, action="save_department", name="engineering")
    engineering = next(iter(stored(project)["departments"]))
    post("departments.php", action="save_department", id=engineering, name="Engineering & Design")
    post("departments.php", action="save_department", name="Unused")
    unused = next(key for key, name in stored(project)["departments"].items() if name == "Unused")
    post("departments.php", action="remove_department", id=unused)
    assert unused not in stored(project)["departments"]

    post("admin.php", 422, action="save_participant", name="Invalid", email="invalid-email")
    post("admin.php", 422, action="save_participant", name="Invalid", email="valid@example.test", department="missing")
    post("admin.php", action="save_participant", name="Alice <script>", email="Alice@Example.Test", department=engineering)
    post("admin.php", 422, action="save_participant", name="Duplicate", email="alice@example.test")
    post("reveal.php", 422, action="generate")
    post("admin.php", action="save_participant", name="Bob", email="bob@example.test")
    post("admin.php", action="save_participant", name="Carol", email="carol@example.test")
    post("admin.php", action="save_participant", name="Temporary", email="temp@example.test")
    people = {person["email"]: key for key, person in stored(project)["participants"].items()}
    post("admin.php", action="remove_participant", id=people["temp@example.test"])
    post("admin.php", action="save_participant", id=people["carol@example.test"], name="Carol Updated", email="carol@example.test")
    post("departments.php", 422, action="remove_department", id=engineering)
    page = request(admin, base, "admin.php")[0]
    assert "Alice &lt;script&gt;" in page and "Alice <script>" not in page
    assert "Class &lt;291&gt;" in page and "Carol Updated" in page and "Temporary" not in page
    request(admin, base, "admin.php?edit=" + people["carol@example.test"])

    post("reveal.php", action="generate")
    state = stored(project)
    draw = state["draw"]["id"]
    assignments = state["draw"]["assignments"]
    assert set(assignments) == {row["recipient"] for row in assignments.values()}
    assert all(giver != row["recipient"] for giver, row in assignments.items())
    post("reveal.php", 422, action="generate")
    post("admin.php", 422, action="remove_participant", id=people["alice@example.test"])
    post("departments.php", 422, action="save_department", name="Locked")
    post("setup.php", 422, name="Changed", theme="winter", budget="12.34")
    request(admin, base, "reveal.php", 403, csrf="wrong", action="reset", draw=draw, confirm="yes")

    page = request(admin, base, "reveal.php")[0]
    assert page.count('class="match"') == 3
    assert "Draw verified" not in page and "These links work only" not in page
    links = dict(re.findall(r'id="link-([^"]+)" type="url" readonly value="([^"]+)"', page))
    assert len(links) == len(set(links.values())) == 3
    alice = people["alice@example.test"]
    bob = people["bob@example.test"]

    page, _ = post("reveal.php", 200, action="reveal_one", draw=draw, giver=alice)
    assert page.count('class="match"') == 1
    bob_match = state["participants"][assignments[bob]["recipient"]]["name"].replace("<", "&lt;").replace(">", "&gt;")
    assert ("Giving to <strong>" + bob_match) not in page
    assert post("reveal.php", 200, action="reveal_all", draw=draw)[0].count('class="match"') == 3
    assert 'class="match"' not in request(admin, base, "reveal.php?hide=1")[0]

    path = links[alice].removeprefix(base)
    page = request(guest, base, path)[0]
    assert "Class &lt;291&gt;" in page and "$12.34" not in page and "theme-winter" in page
    assert "Giving to" not in page and 'class="gift-result"' not in page and "Organizer" not in page
    assert "Open your present" in page and "Exchange on Friday." not in page
    token_from_link = path.split("t=", 1)[1]
    request(guest, base, path[:-1] + ("0" if path[-1] != "0" else "1"), 404)
    page = request(guest, base, "individual.php", t=token_from_link)[0]
    assert 'class="gift-result"' in page and "$12.34" in page and "Exchange on Friday." in page
    recipient_name = state["participants"][assignments[alice]["recipient"]]["name"]
    assert "<h2>" + recipient_name + "</h2>" in page and "example.test" not in page
    assert re.search(r'<h2>[^<]+</h2>', page)

    post("reveal.php", action="send_one", draw=draw, giver=alice)
    assert [address for address, _ in smtp.messages] == [b"alice@example.test"]
    post("reveal.php", action="send_all", draw=draw)
    assert smtp.rejected_bob and len(smtp.messages) == 2
    assert stored(project)["draw"]["assignments"][bob]["sent_at"] is None
    post("reveal.php", action="send_all", draw=draw)
    post("reveal.php", action="send_all", draw=draw)
    assert len(smtp.messages) == 3
    assert "3 of 3 invitations accepted by the mail server" in request(admin, base, "reveal.php")[0]
    for recipient, raw in smtp.messages:
        message = email.message_from_bytes(raw, policy=policy.default)
        person_id = people[recipient.decode()]
        content = message.get_body(preferencelist=("plain",)).get_content()
        assert links[person_id] in content and link_count(content) == 1
        assert "Secret Santa link" in message["Subject"]
        assert str(message["To"]).endswith(recipient.decode() + ">")

    post("reveal.php", 422, action="reset", draw=draw)
    post("reveal.php", action="reset", draw=draw, confirm="yes")
    request(guest, base, path, 404)
    request(guest, base, "individual.php", 404, t=token_from_link)
    post("reveal.php", action="generate")
    post("reveal.php", 422, action="reveal_all", draw=draw)
    request(guest, base, path, 404)
    # Simulate a damaged saved draw in the disposable copy.
    damaged = stored(project)
    current = damaged["draw"]
    current["assignments"][alice]["recipient"] = alice
    (project / "var" / "event.json").write_text(json.dumps(damaged))
    page = request(admin, base, "reveal.php")[0]
    assert "Reset this draw" in page and "individual.php?t=" not in page
    post("reveal.php", 422, action="reveal_all", draw=current["id"])
    post("reveal.php", 422, action="send_all", draw=current["id"])
    assert len(smtp.messages) == 3
    post("reveal.php", action="reset", draw=current["id"], confirm="yes")
    post("logout.php")
    request(admin, base, "reveal.php", 303)

    # Self-service accounts each own a separate exchange.
    assert request(guest, base, "", 303)[1]["Location"] == "signup.php"
    signup = request(admin, base, "signup.php")[0]
    token = hidden(signup, "csrf")
    credentials = dict(email="Organizer@example.test", password="winter-demo-291")
    request(admin, base, "signup.php", 403, csrf="wrong", **credentials)
    post("signup.php", 422, confirmation="mismatch", **credentials)
    post("signup.php", confirmation=credentials["password"], **credentials)
    assert "Alice" not in request(admin, base, "admin.php")[0]
    post("setup.php", 403, name="Old form", theme="winter", budget="5")
    token = hidden(request(admin, base, "setup.php")[0], "csrf")
    post("setup.php", name="First group", theme="Cozy hats", budget="5", participating="no")
    for name in ("Blair", "Drew"):
        post("admin.php", action="save_participant", name=name, email=name.lower() + "@example.test")
    post("reveal.php", action="generate")
    page = request(admin, base, "reveal.php")[0]
    private_link = re.search(r'value="(http[^"]+individual.php\?t=[a-f0-9]{32}\.[a-f0-9]{64})"', page)[1]
    private_token = private_link.split("t=")[1]
    assert "First group" in request(guest, base, private_link.removeprefix(base))[0]
    assert "Drew" in request(guest, base, "individual.php", t=private_token)[0]
    request(guest, base, "individual.php", 404, t="0" * 32 + private_token[32:])
    post("reveal.php", action="send_all", draw=hidden(page, "draw"))
    assert len(smtp.messages) == 5
    assert private_link in email.message_from_bytes(smtp.messages[3][1], policy=policy.default).get_body(preferencelist=("plain",)).get_content()
    post("logout.php")
    token = hidden(request(admin, base, "signup.php")[0], "csrf")
    credentials["email"] = "organizer@example.test"
    post("signup.php", 422, confirmation=credentials["password"], **credentials)
    post("signup.php", email="second@example.test", password="second-test", confirmation="second-test")
    assert "Blair" not in request(admin, base, "admin.php")[0]
    assert "First group" not in request(admin, base, "setup.php")[0]
    token = hidden(request(admin, base, "setup.php")[0], "csrf")
    settings = dict(name="Surprise group", theme="Books & cocoa", budget="18")
    post("setup.php", 422, **settings)
    post("setup.php", 422, participating="yes", **settings)
    post("setup.php", participating="yes", organizer_name="Sam", **settings)
    post("setup.php", participating="yes", organizer_name="Sam", **settings)
    roster = request(admin, base, "admin.php")[0]
    assert "Sam (you)" in roster and "1 total" in roster
    my_id = re.search(r'admin.php[?]edit=([a-f0-9]+)', roster)[1]
    post("admin.php", 422, action="remove_participant", id=my_id)
    for name in ("April", "June"):
        post("admin.php", action="save_participant", name=name, email=name.lower() + "@example.test")
    destination = post("reveal.php", action="generate")[1]["Location"]
    status = request(admin, base, "reveal.php")[0]
    draw_id = hidden(status, "draw")
    assert 'class="match"' not in status and "Reveal all" not in status
    assert "Share link" not in status and status.count("individual.php?t=") == 1
    for action in ("reveal_one", "reveal_all"):
        post("reveal.php", 422, action=action, draw=draw_id, giver=my_id)
    post("setup.php", 422, participating="no", **settings)
    gift = re.search(r'href="(individual.php[?]t=[a-f0-9.]+)"', status)[1]
    assert destination == gift
    wrapped = request(guest, base, gift.removeprefix(base))[0]
    assert "Hi, Sam!" in wrapped and "gift-result" not in wrapped
    opened = request(guest, base, "individual.php", t=gift.split("t=")[1])[0]
    assert "Go to admin page" not in opened and 'href="reveal.php"' not in opened
    request(guest, base, "reveal.php", 303)
    assert "Reveal all" not in request(admin, base, "reveal.php")[0]
    mine = request(admin, base, "individual.php", t=gift.split("t=")[1])[0]
    assert "Go to admin page" in mine
    assert "Reveal all" in request(admin, base, "reveal.php")[0]
    assert "Reveal one match or all assignments" not in request(admin, base, "reveal.php")[0]
    assert "Share gifts online" not in request(admin, base, "reveal.php")[0]
    assert post("reveal.php", 200, action="reveal_all", draw=draw_id)[0].count('class="match"') == 3
    assert post("reveal.php", 200, action="reveal_one", draw=draw_id, giver=my_id)[0].count('class="match"') == 1
    assert "Books &amp; cocoa" in opened and "$18.00" in opened
    post("reveal.php", action="send_all", draw=draw_id)
    assert len(smtp.messages) == 8
    status = request(admin, base, "reveal.php")[0]
    assert "Resend link" in status
    post("reveal.php", action="resend_one", draw=draw_id, giver=hidden(status, "giver"))
    assert len(smtp.messages) == 9
    msg = email.message_from_bytes(smtp.messages[-1][1], policy=policy.default)
    assert msg.get_content_type() == "multipart/alternative"
    url = re.search(r'https?://\S+', msg.get_body(preferencelist=("plain",)).get_content())[0]
    assert f'href="{url}"' in msg.get_body(preferencelist=("html",)).get_content()
    assert "Open your present" in request(guest, base, url.removeprefix(base))[0]
    recovered = request(guest, base, "individual.php", recover="1", t=url[:65]+"\n"+url[65:])[0]
    assert hidden(recovered, "t") == url.split("t=")[1]
    assert "Open your present" in recovered
    main_id = gift.split("t=")[1].split(".")[0]
    post("setup.php", 422, game_action="switch", game_id=private_token.split(".")[0])
    group_links = {}
    for group in ("IT", "Teachers", "Principals"):
        post("setup.php", game_action="create", group_name=group)
        post("admin.php", 403, action="save_participant", name="Stale", email="old@example.test")
        token = hidden(request(admin, base, "setup.php")[0], "csrf")
        post("setup.php", participating="no", name=group, theme="Winter", budget="15")
        assert "0 total" in request(admin, base, "admin.php")[0]
        for person in ("One","Two"):
            post("admin.php", action="save_participant", name=group+person, email=person+"@example.test")
        assert post("reveal.php", action="generate")[1]["Location"] == "reveal.php"
        page = request(admin, base, "reveal.php")[0]
        group_links[group] = re.search(r'value="(http[^"]+individual.php[^"]+)"', page)[1]
    assert len(set(group_links.values())) == 3
    for group, link in group_links.items():
        assert group+"One" in request(guest, base, "individual.php", t=link.split("t=")[1])[0] or group+"Two" in request(guest, base, "individual.php", t=link.split("t=")[1])[0]
        post("setup.php", game_action="switch", game_id=link.split("t=")[1].split(".")[0])
        token = hidden(request(admin, base, "setup.php")[0], "csrf")
        assert group+"One" in request(admin, base, "admin.php")[0]
    post("setup.php", game_action="switch", game_id=main_id)
    token = hidden(request(admin, base, "setup.php")[0], "csrf")
    assert "Open your present" in request(guest, base, gift)[0]
    post("reveal.php", action="reset", draw=draw_id, confirm="yes")
    post("setup.php", participating="no", **settings)
    assert "Sam (you)" not in request(admin, base, "admin.php")[0]
    post("reveal.php", action="generate")
    assert request(admin, base, "reveal.php")[0].count('class="match"') == 2
    post("logout.php")
    token = hidden(request(admin, base, "index.php")[0], "csrf")
    post("index.php", username=credentials["email"], password=credentials["password"])
    assert "Blair" in request(admin, base, "admin.php")[0]
    token = hidden(request(admin, base, "admin.php")[0], "csrf")
    post("logout.php")

    page = request(admin, base, "index.php")[0]
    token = hidden(page, "csrf")
    for _ in range(5):
        request(admin, base, "index.php", 401, csrf=token, username="admin", password="wrong")
    request(admin, base, "index.php", 401, csrf=token, username="admin", password=password)


def link_count(content):
    return len(re.findall(r"individual\.php\?t=[a-f0-9]{64}", content))


def main():
    with tempfile.TemporaryDirectory(prefix="santa-smoke-") as directory, socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0), SMTP
    ) as smtp:
        smtp.daemon_threads = True
        smtp.messages = []
        smtp.rejected_bob = False
        threading.Thread(target=smtp.serve_forever, daemon=True).start()
        root = Path(directory)
        project = root / "project"
        shutil.copytree(PROJECT, project, ignore=shutil.ignore_patterns("var", "config.local.php", ".git"))
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            port = port_probe.getsockname()[1]
        base = f"http://127.0.0.1:{port}/"
        (project / "config.local.php").write_text(
            "<?php return ['offline_test'=>true, 'base_url' => '" + base + "', 'smtp' => ["
            "'host' => '127.0.0.1', 'port' => " + str(smtp.server_address[1])
            + ", 'encryption' => '', 'from_email' => 'organizer@example.test']];"
        )
        created = subprocess.check_output(["php", "bin/create-admin.php"], cwd=project, text=True)
        password = re.search(r"Password: ([a-f0-9]+)", created).group(1)
        duplicate = subprocess.run(["php", "bin/create-admin.php"], cwd=project, capture_output=True)
        assert duplicate.returncode == 1
        sessions = root / "sessions"
        sessions.mkdir()
        log = root / "server.log"
        with log.open("w") as server_log:
            server = subprocess.Popen(
                ["php", "-d", f"session.save_path={sessions}", "-S", f"127.0.0.1:{port}", "-t", "public"],
                cwd=project, stdout=server_log, stderr=server_log
            )
            try:
                for _ in range(50):
                    try:
                        with urllib.request.urlopen(base, timeout=1):
                            break
                    except urllib.error.URLError:
                        if server.poll() is not None:
                            raise RuntimeError(log.read_text())
                        time.sleep(0.05)
                else:
                    raise RuntimeError("PHP server failed to start.")
                run_flow(base, project, password, smtp)
                for _, raw in smtp.messages:
                    mid = email.message_from_bytes(raw, policy=policy.default)["Message-ID"]
                    assert "Message-ID " + str(mid) in log.read_text()
                warnings = re.findall(r"^.*PHP (?:Warning|Fatal error|Deprecated|Notice).*$", log.read_text(), re.M)
                assert not warnings, warnings
            finally:
                server.terminate()
                server.wait(timeout=5)
                smtp.shutdown()
    print("Passed: organizer login, access and CSRF checks, event/roster, draw, guest links, SMTP sends/retry, and reset.")


if __name__ == "__main__":
    main()
