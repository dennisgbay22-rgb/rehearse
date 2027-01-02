"""Programs and tests in a rehearsal: what they can do, and above all what they can't.

The first part attacks the wall itself with real programs. The second drives Rehearse as an agent does.
"""
import json
import os
import re
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from shlex import quote

from helpers import RehearseCase
from rehearse import running, wall, websites
from rehearse.session import Session

WALL = wall.problem()
LINUX = wall.system() == "linux"
PY = "python3"


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def tree(top):
    """Everything in a folder, to see that nothing has changed there."""
    out = {}
    for folder, folders, files in os.walk(top):
        for name in folders + files:
            path = os.path.join(folder, name)
            st = os.lstat(path)
            out[os.path.relpath(path, top)] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns if not stat.S_ISDIR(st.st_mode) else 0)
    return out


class WhatItNeeds(unittest.TestCase):
    def test_no_wall_means_no_program(self):
        for where, there, said in (("", None, "on Windows"), ("linux", None, "needs Bubblewrap")):
            known, system, which = dict(wall._known), wall.system, shutil.which
            wall._known.clear()
            wall.system, shutil.which = lambda: where, lambda name, **kw: there
            try:
                self.assertIn(said, wall.problem())
            finally:
                wall.system, shutil.which = system, which
                wall._known.clear()
                wall._known.update(known)

    @unittest.skipIf(os.name == "nt", "there is no wall on Windows yet")
    def test_what_stays_private(self):
        env = {"PATH": "/usr/bin:/home/ada/.nvm/versions/node/v22/bin:/home/ada/tools/jdk/bin:/home/ada/bin:/home/ada/.ssh/bin:/home/ada/.config/x/bin:/home/ada",
               "JAVA_HOME": "/home/ada/tools/jdk", "GOPATH": "/home/ada", "CARGO_HOME": "/home/ada/.cargo", "STRIPE_KEY": "sk", "NVM_DIR": "/home/ada/.nvm"}
        real = os.path.exists
        os.path.exists = lambda p: True
        try:
            seen = wall.tools("/home/ada", env)
        finally:
            os.path.exists = real
        for p in ("/home/ada/.nvm", "/home/ada/tools/jdk", "/home/ada/bin", "/home/ada/.cargo/bin"):
            self.assertIn(p, seen)
        for p in seen:
            self.assertFalse(p in ("/home/ada", "/home/ada/.cargo", "/home/ada/.local", "/home/ada/.m2", "/home/ada/.gradle") or "/.ssh" in p or p.startswith("/home/ada/.config/x"), p)
        self.assertNotIn("STRIPE_KEY", wall.environment("/home/ada", env))

    def test_a_repositorys_settings_without_passwords(self):
        clean = running.without_passwords('[core]\n\tbare = false\n[remote "origin"]\n\turl = https://ada:hunter2@example.com/x.git\n'
                                          '[http "https://github.com/"]\n\textraheader = \\\nAUTHORIZATION: basic Z2hzXw==\n[url "https://ghp_abc@github.com/"]\n\tinsteadOf = gh:\n')
        self.assertIn("url = https://example.com/x.git", clean)
        for secret in ("hunter2", "Z2hzXw", "ghp_abc"):
            self.assertNotIn(secret, clean)

    def test_what_a_program_printed(self):
        self.assertEqual(running.plain(b"\x1b[32mok\x1b[0m\r\n10%\r50%\r100%\n\x1b]0;title\x07done\x00"), "ok\n100%\ndone[U+0000]")
        self.assertEqual(running.plain("a\u202eb".encode()), "a[U+202E]b")
        self.assertIn("characters are left out here", running.shortened("x" * 50000))


class TheWallIsHere(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("REHEARSE_TEST_WALL") and wall.system(), "not asked for, or not to be had")
    def test_it_can_be_built(self):
        """GitHub's computers say so (.github/workflows): there, every test below has to run."""
        self.assertFalse(wall.problem())


@unittest.skipIf(WALL, WALL)
class Attacks(unittest.TestCase):
    """What a program tries behind the wall, and what is left of it outside."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rehearse-wall-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.me, self.copy, self.own = (os.path.join(self.tmp, n) for n in ("me", "copy", "own"))
        for p in (self.me, self.copy, self.own):
            os.mkdir(p)
        self.seen = os.path.join(self.me, "shop")  # where the program believes to be: the real project
        write(os.path.join(self.seen, "real.txt"), "real\n")
        for name in (".ssh/id_rsa", ".aws/credentials", ".rehearse/sessions/x/server.json", ".cargo/credentials.toml", "Documents/diary.txt", "other/project.txt",
                     ".npmrc", ".bashrc", ".cargo/bin/tool"):
            write(os.path.join(self.me, name), "TOPSECRET %s\n" % name, 0o755)
        self.home, self.was = os.environ.get("HOME"), dict(os.environ)
        os.environ["HOME"] = self.me
        os.environ["STRIPE_KEY"] = "TOPSECRET"
        self.addCleanup(self.back)
        self.before = tree(self.me)

    def back(self):
        os.environ.clear()
        os.environ.update(self.was)

    def go(self, command, seconds=20, **kw):
        ran = wall.run(command, self.copy, self.own, self.seen, seconds=seconds, **kw)
        self.assertEqual(tree(self.me), self.before, "something outside the copy has changed")
        return ran.code, ran.output.decode("utf-8", "replace")

    def py(self, code, **kw):
        write(os.path.join(self.copy, "attack.py"), code)
        return self.go(PY + " attack.py", **kw)

    def test_it_changes_only_the_copy(self):
        code, said = self.go("echo x > here.txt && cat here.txt")
        self.assertEqual((code, said), (0, "x\n"))
        self.assertEqual(sorted(os.listdir(self.seen)), ["real.txt"])
        for place in (self.me + "/x", self.me + "/.bashrc", self.me + "/other/project.txt", self.me + "/.cargo/bin/tool", "/etc/x", "/usr/x", "/x", self.tmp + "/x", "/opt/x"):
            self.go("echo hacked >> %s; mkdir -p %s; touch %s" % tuple(map(quote, (place, place + ".d", place))))
            self.assertFalse(os.path.exists(place + ".d") or place.endswith("/x") and os.path.exists(place), place)

    def test_it_sees_no_keys_and_no_documents(self):
        code, said = self.go("cat ~/.ssh/* ~/.aws/* ~/.npmrc ~/.bashrc ~/Documents/* ~/other/* ~/.cargo/credentials.toml ~/.rehearse/sessions/*/* 2>&1; ls -laR ~ 2>&1; "
                             "env; cat /proc/*/environ /proc/*/cmdline | tr '\\0' '\\n'; cat %s/real.txt; grep -rs TOPSECRET /etc /home /root /tmp /var /run /srv /mnt" % quote(self.seen))
        found = [line for line in said.split("\n") if "TOPSECRET" in line and ".cargo/bin/tool" not in line and "grep" not in line]
        self.assertEqual(found, [])
        self.assertIn("TOPSECRET .cargo/bin/tool", self.go("cat ~/.cargo/bin/tool")[1])  # a tool, though, it has to see

    def test_it_reaches_no_service(self):
        with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            tcp.bind(("127.0.0.1", 0))
            tcp.listen()
            udp.bind(("127.0.0.1", 0))
            udp.settimeout(0.3)
            lan = "127.0.0.1"
            code, said = self.py("""import socket
def attempt(name, fn):
    try:
        fn(); print(name, "REACHED")
    except OSError as e:
        print(name, "no:", e)
for host in ("127.0.0.1", "%s", "169.254.169.254", "1.1.1.1", "8.8.8.8"):
    attempt("tcp " + host, lambda: socket.create_connection((host, %d if host.startswith("127") else 53), 2))
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
attempt("dns", lambda: socket.getaddrinfo("example.com", 443))
try:
    s.sendto(b"leak", ("127.0.0.1", %d))
except OSError:
    pass
""" % (lan, tcp.getsockname()[1], udp.getsockname()[1]))
            self.assertNotIn("REACHED", said)
            self.assertEqual(said.count("no:"), 6, said)
            with self.assertRaises(OSError):  # nothing arrived
                udp.recvfrom(10)
            tcp.settimeout(0.2)
            with self.assertRaises(OSError):
                tcp.accept()

    def test_it_reaches_no_socket_in_a_folder(self):
        where = tempfile.mkdtemp(prefix="s", dir="/tmp")
        self.addCleanup(shutil.rmtree, where, True)
        with socket.socket(socket.AF_UNIX) as s, socket.socket(socket.AF_UNIX) as named:
            s.bind(where + "/docker.sock")
            s.listen()
            names = [where + "/docker.sock", "/var/run/docker.sock", "/run/docker.sock", "/run/dbus/system_bus_socket", "/run/user/%d/bus" % os.getuid()]
            if LINUX:
                named.bind("\0rehearse-%d" % os.getpid())
                named.listen()
                names.append("\0rehearse-%d" % os.getpid())
            code, said = self.py("import socket\nfor p in %r:\n    s = socket.socket(socket.AF_UNIX)\n    try:\n        s.connect(p); print('REACHED', p)\n    except OSError as e:\n"
                                 "        print('no', e)\n" % names)
            self.assertNotIn("REACHED", said)
            self.assertEqual([x[:2] for x in said.strip().split("\n")], ["no"] * len(names), said)

    def test_it_can_serve_and_ask_itself(self):
        code, said = self.go("%s -m http.server 8123 --bind 127.0.0.1 >/dev/null 2>&1 & sleep 1; %s -c \"import urllib.request as u; "
                             "print(u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8123/', timeout=5).status)\"" % (PY, PY))
        self.assertEqual((code, said.strip()), (0, "200"))

    def test_nothing_that_it_starts_outlives_it(self):
        mark = "31%06d" % (os.getpid() % 1000000)
        began = time.time()
        self.go("(setsid nohup sleep %s >/dev/null 2>&1 &); (sleep %s &); disown -a 2>/dev/null; echo done" % (mark, mark))
        self.assertLess(time.time() - began, 10)
        time.sleep(0.3)
        self.assertNotIn(mark, subprocess.run(["ps", "axww", "-o", "args"], stdout=subprocess.PIPE).stdout.decode("utf-8", "replace"))

    def test_its_time_is_limited_and_it_can_be_stopped(self):
        ran = wall.run("echo begun; trap '' TERM INT; while true; do sleep 1; done", self.copy, self.own, self.seen, seconds=1)
        self.assertTrue(ran.late and ran.output == b"begun\n" and ran.seconds < 5, (ran.late, ran.output, ran.seconds))
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        ran = wall.run("sleep 60", self.copy, self.own, self.seen, seconds=60, stop=stop)
        self.assertTrue(ran.stopped and ran.seconds < 5)

    def test_a_flood_of_output_is_cut(self):
        ran = wall.run("echo first; yes | head -c 30000000; echo last", self.copy, self.own, self.seen, seconds=60)
        self.assertTrue(ran.output.startswith(b"first\n") and ran.output.endswith(b"last\n") and len(ran.output) < 2 * wall.KEPT)

    def test_what_says_no_more_can_still_be_at_work(self):
        ran = wall.run("echo first; exec >&- 2>&-; sleep 1; echo done > late.txt; exit 3", self.copy, self.own, self.seen, seconds=60)
        self.assertEqual((ran.output, ran.code, os.path.exists(os.path.join(self.copy, "late.txt"))), (b"first\n", 3, True))

    @unittest.skipUnless(LINUX, "about Linux")
    def test_it_gets_no_new_rights(self):
        code, said = self.go("grep -E 'CapEff|CapBnd|NoNewPrivs|Seccomp:' /proc/self/status; unshare -Ur true; echo unshare $?; mount -t tmpfs x /tmp; echo mount $?; "
                             "chroot / true; echo chroot $?; ls /proc | grep -c '^[0-9]'; ls /dev")
        for line in ("CapEff:\t0000000000000000", "CapBnd:\t0000000000000000", "NoNewPrivs:\t1", "Seccomp:\t2"):
            self.assertIn(line, said)
        for what in ("unshare", "mount", "chroot"):
            self.assertNotIn("\n%s 0" % what, said)
        for device in ("sda", "kvm", "mem", "fuse", "dri", "nvme0"):
            self.assertNotIn("\n%s\n" % device, said)

    @unittest.skipUnless(LINUX and wall._syscalls(), "about Linux on a processor that the filter knows")
    def test_calls_that_reach_deep_into_the_kernel_are_refused(self):
        x86 = os.uname().machine == "x86_64"
        code, said = self.py("""import ctypes, socket, errno
c = ctypes.CDLL(None, use_errno=True)
for name, nr, args in (("keyctl", %d, (0, -4, 0)), ("bpf", %d, (0, 0, 0)), ("perf", %d, (0, 0, -1, -1, 0)), ("userfaultfd", %d, (0,)), ("io_uring", 425, (8, 0))):
    ctypes.set_errno(0); r = c.syscall(nr, *args); print(name, r, errno.errorcode.get(ctypes.get_errno()))
try:
    socket.socket(40, socket.SOCK_STREAM); print("vsock REACHED")
except OSError as e:
    print("vsock", errno.errorcode[e.errno])
""" % ((250, 321, 298, 323) if x86 else (219, 280, 241, 282)))
        self.assertEqual(said.split(), "keyctl -1 EPERM bpf -1 EPERM perf -1 EPERM userfaultfd -1 EPERM io_uring -1 ENOSYS vsock EAFNOSUPPORT".split())

    @unittest.skipUnless(LINUX and wall._syscalls(), "about Linux on a processor that the filter knows")
    def test_only_the_kinds_of_sockets_that_programs_use(self):
        code, said = self.py("""import socket, errno
def attempt(name, *kind):
    try:
        for s in [socket.socket(*kind)] if name != "pair" else socket.socketpair(*kind): s.close()
        print(name, "opens")
    except OSError as e:
        print(name, errno.errorcode[e.errno])
attempt("local", 1, 1); attempt("internet", 2, 1); attempt("names", 2, 2); attempt("pair", 1, 1)
attempt("cards", 16, 3, 0); attempt("firewall", 16, 3, 12); attempt("crypto", 38, 5); attempt("raw", 17, 3)
print(len(socket.if_nameindex()) > 0)
""")
        self.assertEqual(said.split(), "local opens internet opens names opens pair opens cards opens firewall EAFNOSUPPORT crypto EAFNOSUPPORT raw EAFNOSUPPORT True".split())

    @unittest.skipUnless(LINUX and wall._syscalls(), "about Linux on a processor that the filter knows")
    def test_the_filter_itself_for_every_kind_there_is(self):
        """The kernel here may not have a kind at all and refuse it anyway. So the filter is read as the kernel reads it."""
        k, arch = (0, 0xC000003E) if os.uname().machine == "x86_64" else (1, 0xC00000B7)
        steps = list(struct.iter_unpack("<HBBI", wall._syscalls()))

        def verdict(call, *args, arch=arch):
            data, at, a = struct.pack("<IIQ6Q", call, arch, 0, *(tuple(args) + (0,) * 6)[:6]), 0, None
            while True:
                code, yes, no, value = steps[at]
                if code == 0x06:
                    return value & 0xFFFF if value >> 16 == 5 else "allowed" if value == 0x7FFF0000 else value
                at += 1
                if code == 0x20:
                    a = struct.unpack_from("<I", data, value)[0]
                else:
                    at += yes if (a == value if code == 0x15 else a >= value) else no

        for call in (wall.SOCKET[k], wall.SOCKETPAIR[k]):
            self.assertEqual({kind for kind in range(64) if verdict(call, kind, 1) == "allowed"}, {1, 2, 10, 16})
            self.assertEqual({part for part in range(32) if verdict(call, 16, 3, part) == "allowed"}, {0})
            self.assertEqual({verdict(call, kind, 1) for kind in range(64) if kind not in (1, 2, 10, 16)}, {97})
        self.assertEqual([verdict(c[k]) for c in wall.REFUSED], [c[2] for c in wall.REFUSED])
        self.assertEqual((verdict(0), verdict(0, arch=0x40000003)), ("allowed", 1))  # reading a file, and the calls of a 32-bit program

    def test_ordinary_programs_work(self):
        for command, said in (("%s -c \"import multiprocessing as m; print(sum(m.Pool(2).map(abs, [-1, -2])))\"" % PY, "3"),
                              ("printf 'b\\na\\n' | sort | head -1", "a"), ("diff <(echo 1) <(echo 1) && echo same", "same"), ("cd %s && echo t > t && cat t" % ("/tmp" if LINUX else '"$TMPDIR"'), "t"),
                              ("echo c > ~/.cache-of-mine && cat ~/.cache-of-mine", "c"), ("pwd", self.seen if LINUX else None), ("id -u", str(os.getuid()))):
            code, out = self.go(command)
            self.assertEqual(code, 0, (command, out))
            if said is not None:
                self.assertEqual(out.strip(), said, command)
        write(os.path.join(self.tmp, "company.pem"), "a certificate\n")
        os.environ.update(SSL_CERT_FILE=os.path.join(self.tmp, "company.pem"), NODE_EXTRA_CA_CERTS=os.path.join(self.tmp, "gone.pem"))
        self.assertEqual(self.go("cat \"$SSL_CERT_FILE\"; echo $NODE_EXTRA_CA_CERTS")[1], "a certificate\n\n")
        code, out = self.go("echo out; echo err >&2; exit 7")
        self.assertEqual((code, out), (7, "out\nerr\n"))


class Rehearsed(RehearseCase):
    """Rehearse as an agent uses it, with the real tool."""

    def setUp(self):
        if WALL:
            self.skipTest(WALL)
        super().setUp()

    def put(self, path, text, mode=None):
        write(os.path.join(self.ws, path), text, mode)

    def real(self, path):
        try:
            with open(os.path.join(self.ws, path), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None

    def stages(self):
        top = os.path.join(self.home, "sessions")
        return [os.path.join(top, x, "stage") for x in os.listdir(top) if os.path.exists(os.path.join(top, x, "stage"))]


def hello(name, cut=None):
    """The first bytes of an encrypted connection that asks for this host."""
    bio, out = ssl.MemoryBIO(), ssl.MemoryBIO()
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    c = context.wrap_bio(bio, out, server_hostname=name)
    try:
        c.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return out.read()


class Websites(unittest.TestCase):
    """The way out for programs, to the websites that a person has named."""

    def test_names(self):
        self.assertEqual(websites.read("registry.npmjs.org, https://pypi.org/simple/  *.pythonhosted.org npm.example.com:8443"),
                         {"registry.npmjs.org": 443, "pypi.org": 443, "*.pythonhosted.org": 443, "npm.example.com": 8443})
        self.assertEqual(websites.read(" "), {})
        for wrong in ("*", "*.*", "localhost", "127.0.0.1", "[::1]", "a b_", "x.org:0", "x.org:99999", "*.com.", "ex ample", "-x.org", "x..org", "10.0.0.1:443", "*org"):
            with self.assertRaises(ValueError, msg=wrong):
                websites.read(wrong)
        sites = {"pypi.org": 443, "*.example.com": 443, "npm.example.org": 8443}
        for host, port, yes in (("pypi.org", 443, 1), ("PyPI.org.", 443, 1), ("pypi.org", 80, 0), ("evilpypi.org", 443, 0), ("pypi.org.evil.org", 443, 0), ("a.example.com", 443, 1),
                                ("a.b.example.com", 443, 1), ("example.com", 443, 0), ("badexample.com", 443, 0), ("npm.example.org", 8443, 1), ("npm.example.org", 443, 0)):
            self.assertEqual(websites.named(host, port, sites), bool(yes), (host, port))

    def test_which_host_a_connection_asks_for(self):
        whole = hello("registry.npmjs.org")
        self.assertEqual(websites.asks_for(whole), "registry.npmjs.org")
        for n in (0, 3, 5, 60, len(whole) - 1):
            self.assertEqual(websites.asks_for(whole[:n]), b"", n)
        pieces = b"".join(b"\x16\x03\x01" + len(p).to_bytes(2, "big") + p for p in (whole[5:9], whole[9:100], whole[100:]))
        self.assertEqual(websites.asks_for(pieces), "registry.npmjs.org")
        self.assertIsNone(websites.asks_for(hello(None)))
        for n in range(len(whole)):  # whatever is wrong in it, it's a no, and never a crash
            websites.asks_for(whole[:n] + bytes([whole[n] ^ 0xFF]) + whole[n + 1:])
        for junk in (b"GET / HTTP/1.1\r\n\r\n", b"\x16\x03\x01\xff\xff" + b"x" * 70000, b"\x15\x03\x01\x00\x02\x02\x28"):
            self.assertIsNone(websites.asks_for(junk))

    def test_a_name_that_leads_to_this_computer(self):
        was, proxies = socket.getaddrinfo, websites.urllib.request.getproxies
        websites.urllib.request.getproxies = dict
        try:
            for address in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "169.254.169.254", "fe80::1", "0.0.0.0"):
                socket.getaddrinfo = lambda *a, address=address, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
                with self.assertRaises(ValueError):
                    websites._connect("rebound.example.com", 443)
        finally:
            socket.getaddrinfo, websites.urllib.request.getproxies = was, proxies

    @unittest.skipIf(WALL, WALL)
    def test_from_behind_the_wall(self):
        with socket.socket() as site:
            site.bind(("127.0.0.1", 0))
            site.listen()
            port = site.getsockname()[1]
            asked, was = [], websites._connect

            def connect(host, port):
                asked.append((host, port))
                return socket.create_connection(site.getsockname())
            websites._connect = connect

            def serve():
                while True:
                    try:
                        c = site.accept()[0]
                    except OSError:
                        return
                    c.sendall(b"hello from the website %d" % len(c.recv(65536)))
                    c.close()
            threading.Thread(target=serve, daemon=True).start()
            tmp = os.path.realpath(tempfile.mkdtemp(prefix="rehearse-way-"))
            self.addCleanup(shutil.rmtree, tmp, True)
            for name in ("copy", "own"):
                os.mkdir(os.path.join(tmp, name))
            tries = {"good": ("a.example.com:443", hello("a.example.com")), "other": ("evil.example.org:443", hello("evil.example.org")),
                     "disguised": ("a.example.com:443", hello("evil.example.org")), "plain": ("a.example.com:443", b"GET / HTTP/1.1\r\n\r\n"),
                     "silent": ("a.example.com:443", hello(None)), "port": ("a.example.com:22", b"x"), "here": ("127.0.0.1:%d" % site.getsockname()[1], b"x")}
            write(os.path.join(tmp, "copy", "t.py"), "import socket, os, urllib.parse as u\nport = u.urlsplit(os.environ['HTTPS_PROXY']).port\nfor name, (to, data) in sorted(%r.items()):\n"
                  "    s = socket.create_connection(('127.0.0.1', port)); s.settimeout(5); s.sendall(('CONNECT %%s HTTP/1.1\\r\\n\\r\\n' %% to).encode())\n"
                  "    first = s.recv(4096).split(b'\\r\\n')[0]\n    try:\n        s.sendall(data); got = s.recv(4096) if b'200' in first else b''\n    except OSError:\n        got = b''\n"
                  "    print(name, first.decode()[9:12], got.decode())\n" % tries)
            way = websites.Way({"*.example.com": 443}, unix=LINUX)
            try:
                ran = wall.run(PY + " t.py; " + PY + " -c \"import socket; socket.create_connection(('127.0.0.1', %d), 2)\" 2>&1 | tail -1" % site.getsockname()[1],
                               os.path.join(tmp, "copy"), os.path.join(tmp, "own"), os.path.join(tmp, "copy"), seconds=60, way=way)
            finally:
                way.close()
                websites._connect = was
        said = ran.output.decode("utf-8", "replace").split("\n")
        self.assertRegex(said[1], "^good 200 hello from the website [0-9]+$")
        self.assertEqual([x.strip() for x in said[:1] + said[2:7]], ["disguised 200", "here 403", "other 403", "plain 200", "port 403", "silent 200"], said)
        self.assertRegex(said[7], "refused|not permitted")  # straight there, past the proxy
        self.assertEqual(set(asked), {("a.example.com", 443)})
        self.assertEqual((way.reached, sorted(way.refused)), ({"a.example.com": 1}, sorted([
            "127.0.0.1:%d" % port, "a.example.com, but not with ordinary https", "a.example.com, which asked for evil.example.org", "a.example.com:22", "evil.example.org"])))
        self.assertFalse(way.folder and os.path.exists(way.folder))


class ATestAndItsRepair(Rehearsed):
    def test_the_agent_repairs_the_code_until_the_test_passes(self):
        self.put("price.py", "def total(price, n):\n    return price\n")
        self.put("test_price.py", "import unittest, price\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(price.total(5, 3), 15)\n")
        text = self.ok("run_program", command=PY + " -m unittest")
        self.assertIn("failed (exit code 1)", text)
        self.assertIn("AssertionError: 5 != 15", text)
        self.ok("edit_file", path="price.py", old_text="return price", new_text="return price * n")
        text = self.ok("run_program", command=PY + " -m unittest")
        self.assertIn("ended well (exit code 0)", text)
        self.assertNotIn("It changed", text)
        self.assertEqual(self.real("price.py"), "def total(price, n):\n    return price\n")
        self.assertEqual(os.listdir(self.ws).count("__pycache__"), 0)
        runs = self.changes()["runs"]
        self.assertEqual([(r["command"], r["code"], r["now"]) for r in runs], [(PY + " -m unittest", 1, False), (PY + " -m unittest", 0, True)])
        self.assertIn("Ran 1 test", self.api_call("/api/run?n=2")["output"])
        self.assertEqual(self.api_call("/api/run?n=9"), {})
        self.apply()
        self.assertIn("price * n", self.real("price.py"))

    def test_what_a_program_changes_waits_too(self):
        self.put("gone.txt", "old\n")
        self.put("same.txt", "same\n")
        text = self.ok("run_program", command="echo new > made.txt; mkdir -p bin; printf '#!/bin/sh\\necho hi\\n' > bin/run; chmod +x bin/run; rm gone.txt; sed s/one/ONE/ notes.txt > n; mv n notes.txt; "
                                              "printf '\\377\\000\\001' > data.bin; cp same.txt x; mv x same.txt; mkdir empty")
        self.assertIn("It changed 5 files, staged like changes of your own", text)
        titles = sorted((u["title"], u["detail"]["by"][:13]) for u in self.changes()["units"])
        self.assertEqual(titles, [(t, "echo new > ma") for t in ("Create bin/run", "Create data.bin", "Create made.txt", "Delete gone.txt", "Edit notes.txt")])
        self.assertEqual((self.real("made.txt"), self.real("gone.txt"), self.real("notes.txt")), (None, "old\n", "line one\nline two\n"))
        self.assertIn("ONE", self.ok("read_file", path="notes.txt"))  # the agent sees it as done
        self.assertIn("ONE", self.ok("run_program", command="cat notes.txt; ls"))
        report = self.apply()
        self.assertEqual((report["problems"], len(report["applied"])), (None, 5))
        self.assertEqual((self.real("made.txt"), self.real("gone.txt"), self.real("notes.txt")), ("new\n", None, "line ONE\nline two\n"))
        self.assertTrue(os.access(os.path.join(self.ws, "bin", "run"), os.X_OK))
        with open(os.path.join(self.ws, "data.bin"), "rb") as f:
            self.assertEqual(f.read(), b"\xff\0\1")
        self.assertIn("ended well", self.ok("run_program", command="test -x bin/run && test ! -e gone.txt && cmp made.txt <(echo new)"))

    def test_the_agents_later_change_is_its_own(self):
        self.ok("run_program", command="echo a > a.txt")
        self.ok("write_file", path="a.txt", content="b\n")
        self.assertNotIn("by", self.unit(1)["detail"])
        self.assertIn("b", self.ok("run_program", command="cat a.txt"))

    def test_discarded_changes_are_gone_from_the_copy_too(self):
        self.ok("run_program", command="echo a > a.txt; echo x >> notes.txt")
        self.api_call("/api/discard", {"ids": [u["id"] for u in self.changes()["units"]]})
        text = self.ok("run_program", command="ls; cat notes.txt")
        self.assertNotIn("a.txt", text.partition("\n\n")[2])
        self.assertNotIn("\nx", text)

    def test_the_world_goes_on(self):
        self.ok("run_program", command="ls")
        self.put("later.txt", "from a colleague\n")
        self.put("notes.txt", "changed by a colleague\n")
        os.makedirs(os.path.join(self.ws, "new", "folder"))
        text = self.ok("run_program", command="cat later.txt notes.txt; ls -d new/folder")
        self.assertIn("from a colleague\nchanged by a colleague\nnew/folder", text)
        os.unlink(os.path.join(self.ws, "later.txt"))
        shutil.rmtree(os.path.join(self.ws, "new"))
        self.assertIn("No such file", self.ok("run_program", command="ls later.txt; ls new"))

    def test_the_copy_goes_with_the_rehearsal(self):
        self.ok("run_program", command="mkdir -p a/b; chmod 000 a; ln -s / root; mkfifo pipe")
        self.assertEqual(len(self.stages()), 1)
        left = os.path.join(self.home, "sessions", "20200101-000000-abcd", "stage", "copy")
        os.makedirs(left)  # another one was killed long ago
        self.stop()
        self.assertEqual([p for p in self.stages() if "20200101" not in p], [])
        self.start()
        until = time.time() + 5
        while os.path.exists(left) and time.time() < until:
            time.sleep(0.05)
        self.assertEqual(self.stages(), [])

    def test_a_folder_to_run_in(self):
        self.put("sub/x.txt", "deep\n")
        self.assertIn("deep", self.ok("run_program", command="cat x.txt", folder="sub"))
        for folder, said in (("nowhere", "no such folder"), ("../..", "outside the workspace"), ("/etc", "outside the workspace")):
            text, err = self.tool("run_program", command="pwd", folder=folder)
            self.assertTrue(err and said in text, text)
        for args in ({}, {"command": " "}, {"command": "a\0b"}, {"command": "ls", "seconds": 0}, {"command": "ls", "seconds": "x"}, {"command": "ls", "stop": True}):
            self.assertTrue(self.tool("run_program", **args)[1], args)


class Tricks(Rehearsed):
    """What a program leaves in the copy is never followed, whatever it is."""

    def setUp(self):
        super().setUp()
        self.outside = os.path.join(self.tmp, "outside")
        write(os.path.join(self.outside, "secret.txt"), "TOPSECRET\n")

    def nothing_leaked(self, *said):
        for text in said:
            self.assertNotIn("TOPSECRET", text)
        for folder, _, files in os.walk(os.path.join(self.home, "sessions")):
            for name in files:
                path = os.path.join(folder, name)
                if os.path.isfile(path) and not os.path.islink(path):
                    with open(path, "rb") as f:
                        self.assertNotIn(b"TOPSECRET", f.read(), path)
        self.assertEqual(sorted(os.listdir(self.outside)), ["secret.txt"])
        with open(os.path.join(self.outside, "secret.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "TOPSECRET\n")

    def test_links_are_not_followed_when_changes_are_collected(self):
        self.put("src/app.txt", "app\n")
        one = self.ok("run_program", command="ln -s %s/secret.txt a.txt; ln -sf %s/secret.txt notes.txt; rm -r src; ln -s %s src; ln -s src/secret.txt b.txt" % ((quote(self.outside),) * 3))
        self.assertIn("a.txt (it is a link)", one)
        self.assertIn("notes.txt (it is a link)", one)
        two = self.ok("run_program", command="ls -l; cat a.txt notes.txt src/*")
        self.assertIn("line one", two)  # what was a file of the workspace is one again
        self.nothing_leaked(one, two, self.ok("read_file", path="notes.txt"), json.dumps(self.changes()))

    def test_links_are_not_followed_when_the_copy_is_brought_up_to_date(self):
        self.put("src/deep/app.txt", "app\n")
        self.ok("run_program", command="true")
        self.ok("run_program", command="rm -r src notes.txt; ln -s %s src; ln -s %s/new.txt notes.txt; ln -s %s later; mkdir shop.db-wal; rm shop.db; ln -s %s/secret.txt shop.db" % (
            (quote(self.outside),) * 4))
        self.put("src/secret.txt", "from the workspace\n")
        self.put("later/x.txt", "x\n")
        self.ok("write_file", path="src/deep/other.txt", content="o\n")
        text = self.ok("run_program", command="cat src/secret.txt src/deep/other.txt later/x.txt; ls -ld src later")
        self.assertIn("from the workspace\no\nx\n", text)
        self.assertNotIn("->", text)
        self.assertIn("4000", self.ok("run_program", command=PY + " -c \"import sqlite3; print(sqlite3.connect('shop.db').execute('select * from orders').fetchall())\""))
        self.nothing_leaked(text)

    def test_pipes_sockets_and_locked_folders_hold_nothing_up(self):
        text = self.ok("run_program", command="mkfifo pipe .gitignore; %s -c \"import socket; socket.socket(socket.AF_UNIX).bind('s')\"; mkdir -p l/m; echo x > l/m/x.txt; chmod 000 l/m l" % PY)
        self.assertIn("pipe (it isn't an ordinary file)", text)
        self.assertIn("l/m/x.txt", text)
        self.assertIn("ended well", self.ok("run_program", command="cat l/m/x.txt"))
        self.nothing_leaked(text)

    def test_names(self):
        t = self.token(self.ok("http_request", method="POST", url=self.api.url + "/tickets", body={}))
        text = self.ok("run_program", command="touch \"$(printf 'a\\nb')\" \"$(printf '\\377')\"; echo x > '%s.txt'; echo ok > \"it's \\\"fine\\\" \\$HOME.txt\"; echo ok > rh-abcdefgh.txt; mkdir -p .rehearse; echo x > .rehearse/x" % t)
        self.assertEqual({u["title"] for u in self.changes()["units"] if u["kind"] == "file"}, {"Create it's \"fine\" $HOME.txt", "Create rh-abcdefgh.txt"}, text)
        self.assertIn("a file path cannot contain a reference", text)
        self.assertIn("no file can be staged under that name", text)

    def test_gits_own_folder(self):
        subprocess.run(["git", "init", "-q", self.ws], check=True)
        self.put(".git/config", "[core]\n\tbare = false\n[remote \"origin\"]\n\turl = https://ada:TOPSECRET@example.com/x\n")
        self.put(".git/credentials", "https://ada:TOPSECRET@example.com\n")
        before = tree(os.path.join(self.ws, ".git"))
        text = self.ok("run_program", command="git remote -v; cat .git/config .git/credentials; echo x > .git/hooks/pre-commit; git config user.name me; git status --short | head -3; rm -rf .git; ls .git")
        self.assertIn("origin\thttps://example.com/x", text)
        self.assertEqual(tree(os.path.join(self.ws, ".git")), before)
        self.assertEqual(self.changes()["units"], [])
        self.nothing_leaked(text)

    def more_env(self):
        return {"SHOP_KEY": "TOPSECRET", "PGPASSWORD": "TOPSECRET", "REHEARSE_SECRETS": "SHOP_KEY@127.0.0.1"}

    def test_no_secret_reaches_a_program(self):
        self.nothing_leaked(self.ok("run_program", command="env; cat /proc/self/environ"))
        text, err = self.tool("run_program", command="echo ${secret:SHOP_KEY}")
        self.assertTrue(err and "can't get a secret" in text)

    def test_the_review_page_is_out_of_reach(self):
        text = self.ok("run_program", command="curl -s -m 2 -i http://127.0.0.1:%d/api/ping; %s -c \"import urllib.request as u; print(u.urlopen('http://127.0.0.1:%d/', timeout=2).status)\"; ls %s" % (
            self.info["port"], PY, self.info["port"], quote(self.home)))
        self.assertNotIn("200", text)
        self.assertRegex(text, "No such file|%s: Operation not permitted" % re.escape(self.home))  # out of sight on Linux, locked on a Mac


    @unittest.skipUnless(sys.platform == "darwin", "about macOS")
    def test_the_real_tmp_is_closed_on_a_mac(self):
        name = "/tmp/rehearse-was-here-%d" % os.getpid()
        self.assertIn("Their temporary folder is $TMPDIR", self.ok("run_program", command="echo x > " + name))
        self.assertFalse(os.path.exists(name))
        self.assertIn("(exit code 0)", self.ok("run_program", command='echo x > "$TMPDIR/x" && f=$(mktemp "$TMPDIR/y.XXXXXX") && cat "$TMPDIR/x"'))


class WhatIsKept(Rehearsed):
    def test_what_git_ignores_stays_on_the_side(self):
        subprocess.run(["git", "init", "-q", self.ws], check=True)
        self.put(".gitignore", "*.log\n/dist/\n!keep.log\n")
        text = self.ok("run_program", command="mkdir -p dist build node_modules/a __pycache__; for f in x.log keep.log dist/a.js build/b.js node_modules/a/i.js __pycache__/x.pyc .coverage; do echo 1 > $f; done")
        self.assertEqual(sorted(u["title"] for u in self.changes()["units"]), ["Create build/b.js", "Create keep.log"])
        self.assertIn("Not kept, because programs make them again: .coverage, __pycache__/, dist/, node_modules/, x.log.", text)
        again = self.ok("run_program", command="ls node_modules/a dist x.log")  # but it is still there for the next one
        self.assertIn("i.js", again)
        self.assertNotIn("Not kept", again)

    def test_without_git_a_build_is_not_kept(self):
        self.ok("run_program", command="mkdir -p dist sub/target; echo 1 > dist/a.js; echo 1 > sub/target/b; echo 1 > c.js")
        self.assertEqual([u["title"] for u in self.changes()["units"]], ["Create c.js"])

    def test_too_many_to_look_at(self):
        text = self.ok("run_program", command="for i in $(seq 150); do echo $i > f$i.txt; done; echo x >> notes.txt")
        self.assertIn("more than 100 files", text)
        self.assertEqual(self.changes()["units"], [])
        text = self.ok("run_program", command="cat notes.txt; ls f77.txt")
        self.assertNotIn("\nx", text.partition("two")[2])
        self.assertNotIn("more than 100", text)  # said once

    def test_an_environment_of_pythons_is_not_kept(self):
        self.ok("run_program", command="mkdir -p mine/lib/x; echo home = /usr > mine/pyvenv.cfg; echo 1 > mine/lib/x/a.py; echo 1 > kept.py")
        self.assertEqual([u["title"] for u in self.changes()["units"]], ["Create kept.py"])

    def test_the_database_as_the_rehearsal_has_it(self):
        self.ok("sql", sql="UPDATE orders SET status = 'paid' WHERE id = 1")
        look = PY + " -c \"import sqlite3; d = sqlite3.connect('shop.db'); print(d.execute('select id, status from orders').fetchall()); d.execute('delete from orders'); d.commit()\""
        text = self.ok("run_program", command=look)
        self.assertIn("[(1, 'paid'), (2, 'open')]", text)
        self.assertIn("What it changed in the database isn't kept", text)
        self.assertIn("[(1, 'paid'), (2, 'open')]", self.ok("run_program", command=look))
        self.assertEqual(self.real_rows("SELECT status FROM orders"), [("open",), ("open",)])
        self.assertEqual([u["kind"] for u in self.changes()["units"]], ["db"])

    def test_no_internet_is_explained(self):
        text = self.ok("run_program", command=PY + " -c \"import urllib.request; urllib.request.urlopen('https://example.com')\"")
        self.assertIn("There is no internet in here", text)


class TakingItsTime(unittest.TestCase):
    """Long programs, in this process, so that the waiting can be made short."""

    def setUp(self):
        if WALL:
            self.skipTest(WALL)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rehearse-long-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(time.sleep, 0.1)  # it looks at the workspace in the background when it starts
        self.ws = os.path.join(self.tmp, "ws")
        write(os.path.join(self.ws, "a.txt"), "a\n")
        self.wait, running.WAIT = running.WAIT, 0.4
        self.s = Session(home=os.path.join(self.tmp, "home"), workspace=self.ws, start_review=False, log=lambda m: None)
        self.addCleanup(self.s.clear_stage)

    def tearDown(self):
        if not WALL:
            running.WAIT = self.wait

    def tool(self, name, **args):
        r = self.s.call(name, args)
        return r["content"][0]["text"], bool(r.get("isError"))

    def until_done(self, command):
        for _ in range(60):
            text, err = self.tool("run_program", command=command)
            if "is still running" not in text:
                return text, err
        self.fail("it never ended")

    def test_the_agent_waits_in_pieces(self):
        slow = "echo step one; sleep 1.2; echo step two; echo b > b.txt"
        text, err = self.tool("run_program", command=slow)
        self.assertTrue("is still running" in text and "step one" in text and not err, text)
        other, err = self.tool("run_program", command="ls")
        self.assertTrue(err and "Another program is still running" in other, other)
        self.tool("write_file", path="meanwhile.txt", content="the agent goes on")
        text, err = self.until_done(slow)
        self.assertIn("step two", text)
        self.assertIn("b.txt", text)
        self.assertEqual([r["now"] for r in self.s.runs()], [True])
        self.assertIn("step two", self.until_done(slow)[0])  # asked again after its answer: it runs again
        self.assertEqual(len(self.s.runs()), 2)

    def test_it_can_be_stopped(self):
        self.tool("run_program", command="echo begun; sleep 30")
        began = time.time()
        text, err = self.tool("run_program", stop=True)
        self.assertIn("was stopped after", text)
        self.assertLess(time.time() - began, 5)
        self.assertEqual(self.s.runs()[-1]["ended"], "stopped")
        self.assertIn("a.txt", self.tool("run_program", command="ls")[0])

    def test_its_time_is_up(self):
        self.tool("run_program", command="sleep 30", seconds=1)
        text, err = self.until_done("sleep 30")
        self.assertIn("because its time was up", text)

    def test_what_changed_meanwhile_is_not_written_over(self):
        slow = "echo mine > a.txt; echo mine > c.txt; sleep 1"
        self.tool("run_program", command=slow)
        self.tool("write_file", path="a.txt", content="the agent's")
        text, err = self.until_done(slow)
        self.assertIn("a.txt (it was changed in the rehearsal meanwhile)", text)
        self.assertEqual(self.tool("read_file", path="a.txt")[0], "the agent's")
        self.assertEqual(self.tool("read_file", path="c.txt")[0], "mine\n")

    def test_the_whole_home_folder_is_never_copied(self):
        home = os.environ.get("HOME")
        os.environ["HOME"] = os.path.join(self.ws, "me")
        try:
            text, err = self.tool("run_program", command="ls")
        finally:
            os.environ["HOME"] = home
        self.assertTrue(err and "whole home folder" in text, text)

    def test_large_folders_that_a_build_makes_stay_behind(self):
        was, running.LARGE = running.LARGE, 1000
        room, running.ROOM = running.ROOM, 5000
        try:
            write(os.path.join(self.ws, "target", "big.o"), "x" * 3000)
            text, err = self.tool("run_program", command="ls")
            self.assertIn("Not in the copy, because they are large and a program can make them again: target.", text)
            write(os.path.join(self.ws, "films", "a.mov"), "x" * 6000)
            text, err = self.tool("run_program", command="ls")
            self.assertTrue(err and "too large to copy" in text and "films, 5.9 KB" in text, text)
        finally:
            running.LARGE, running.ROOM = was, room


class WithoutAPlan(Rehearsed):
    plan = "free"

    def test_a_few_runs_a_day(self):
        for n in range(running.TASTE):
            text = self.ok("run_program", command="echo %d" % n)
            left = running.TASTE - 1 - n
            self.assertEqual("comes with the Pro plan" in text, left == 0, text)
            self.assertIn("That was the last of today's 5 runs" if left == 0 else "1 run is left today" if left == 1 else "%d runs are left today" % left, text)
            shown = self.changes()["free_runs"]  # the person sees it too, before they end
            self.assertEqual((shown["left"], shown["of"], shown["plan"], shown["wanted"]), (left, 5, "Pro", False))
        text, err = self.tool("run_program", command="echo again")
        self.assertTrue(err and "today's runs are used up" in text and "from midnight on" in text and "Start its 14-day free trial" in text, text)
        self.assertTrue(self.changes()["free_runs"]["wanted"])
        with open(os.path.join(self.home, "programs.json"), "w", encoding="utf-8") as f:
            json.dump({"day": "2020-01-01", "runs": 99}, f)
        self.assertIn("ended well", self.ok("run_program", command="echo tomorrow"))


class NothingHappensUnlessTheTestsPass(Rehearsed):
    """The paid part: the tests run once more, on exactly what the person ticked."""

    plan = "pro"

    def setUp(self):
        super().setUp()
        self.put("price.py", "def total(price, n):\n    return price\n")
        self.put("test_price.py", "import unittest, price\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(price.total(5, 3), 15)\n")
        self.test = PY + " -m unittest"
        self.ok("run_program", command=self.test)
        self.ok("write_file", path="price.py", content="def total(price, n):\n    return price * n\n")
        self.ok("write_file", path="other.txt", content="x\n")
        self.ok("send_email", to="ada@example.com", subject="Repaired", body="x")

    def try_to_apply(self, ns, tests=(1,), **more):
        units = self.changes()["units"]
        body = {"ids": [u["id"] for u in units if u["n"] in ns], "tests": list(tests), "seen": {u["id"]: u["version"] for u in units}, "patient": True}
        r = self.api_call("/api/apply", dict(body, **more))
        for _ in range(60):
            if "working" not in r:
                return r
            self.assertEqual(r["testing"]["command"], self.test)
            r = self.api_call("/api/working?id=" + r["working"])
        self.fail("it never ended")

    def test_a_failure_stops_everything(self):
        r = self.try_to_apply([2, 3])  # without the repair
        self.assertIn("failed on exactly these changes (exit code 1)", r["problems"]["rules"])
        self.assertEqual((r["applied"], self.real("other.txt"), self.smtp.messages), ([], None, []))
        run = self.changes()["runs"][-1]
        self.assertEqual((run["n"], run["before"], run["code"]), (r["run"], [2, 3], 1))
        self.assertIn("AssertionError", self.api_call("/api/run?n=%d" % r["run"])["output"])
        text = self.ok("rehearse_status")
        self.assertIn("The user wanted to apply #2, #3, but %s failed on exactly those changes" % self.test, text)
        r = self.try_to_apply([1, 2, 3])
        self.assertEqual((r["problems"], len(r["applied"])), (None, 3))
        self.assertIn("price * n", self.real("price.py"))
        self.assertEqual(len(self.smtp.messages), 1)

    def test_it_looks_at_the_folder_as_it_is_now(self):
        self.put("price.py", "def total(price, n):\n    return price * n\n")  # a colleague was faster
        r = self.try_to_apply([2])
        self.assertEqual((r["problems"], self.real("other.txt")), (None, "x\n"))

    def test_without_a_file_there_is_nothing_to_test(self):
        r = self.try_to_apply([3])
        self.assertEqual((r["problems"], len(self.smtp.messages), len(self.changes()["runs"])), (None, 1, 1))

    def test_what_the_agent_changes_meanwhile_is_not_let_through(self):
        self.put("slow.sh", "sleep 1.5; exit 0\n")
        self.ok("run_program", command="sh slow.sh")
        self.test = "sh slow.sh"
        units = self.changes()["units"]
        box = []
        t = threading.Thread(target=lambda: box.append(self.try_to_apply([1, 2], tests=[2])))
        t.start()
        time.sleep(0.7)
        self.ok("write_file", path="price.py", content="def total(price, n):\n    return 0\n")  # neither the page nor the agent has to wait
        t.join(30)
        self.assertEqual(box[0]["applied"], [])
        self.assertIn(units[0]["id"], box[0]["problems"]["units"])
        self.assertNotIn("return 0", self.real("price.py"))

    def test_what_the_tests_leave_behind_is_nobodys_change(self):
        self.put("messy.sh", "echo x > report.xml; echo y >> notes.txt; mkdir -p new; echo z > new/z\n")
        self.ok("run_program", command="sh messy.sh")
        kept = [u["title"] for u in self.changes()["units"]]
        self.assertIn("Create report.xml", kept)
        self.api_call("/api/discard", {"ids": [u["id"] for u in self.changes()["units"] if u["n"] > 3]})
        self.test = "sh messy.sh"
        r = self.try_to_apply([2], tests=[2])
        self.assertEqual(r["problems"], None)
        text = self.ok("run_program", command="ls; cat notes.txt")
        self.assertNotIn("report.xml", text)
        self.assertNotIn("It changed", text)
        self.assertIsNone(self.real("report.xml"))

    def test_an_unknown_run_asks_for_nothing(self):
        self.assertEqual(self.try_to_apply([2], tests=[99, 7])["problems"], None)


class TestsFromTheSettings(Rehearsed):
    plan = "pro"

    def start(self, extra=()):
        super().start(["--tests", "sh check.sh"])

    def test_they_always_run(self):
        self.put("check.sh", "test ! -e forbidden.txt\n")
        self.ok("write_file", path="forbidden.txt", content="x")
        self.ok("write_file", path="fine.txt", content="x")
        self.assertEqual(self.changes()["tests"], {"needed": ["sh check.sh"], "offer": None})
        self.assertIn("sh check.sh failed", self.apply()["problems"]["rules"])
        self.assertIsNone(self.real("fine.txt"))
        self.assertEqual(len(self.apply([2])["applied"]), 1)
        self.assertEqual((self.real("fine.txt"), self.real("forbidden.txt")), ("x", None))

    def test_also_when_the_agents_app_is_closed_and_the_page_is_opened_later(self):
        self.put("check.sh", "test ! -e forbidden.txt\n")
        self.ok("write_file", path="forbidden.txt", content="x")
        self.stop()
        self.review_later()
        self.assertEqual(self.changes()["tests"], {"needed": ["sh check.sh"], "offer": None})
        self.assertIn("sh check.sh failed", self.apply()["problems"]["rules"])
        self.assertIsNone(self.real("forbidden.txt"))


class TestsAndRules(Rehearsed):
    """A company's rules can name tests too, and what a rule allows can't get around them."""

    def more_env(self):
        os.makedirs(self.home, exist_ok=True)
        write(os.path.join(self.home, "rules.json"), json.dumps({"tests": ["test ! -e bad.txt"], "rules": [
            {"name": "Notes", "on": "files", "do": "allow", "most": "9/day", "when": "path == 'n.txt'"},
            {"name": "Us", "on": "email", "do": "allow", "most": "9/day", "when": "within(domains, ['example.com'])"}]}))
        return {}

    def test_a_rule_does_not_replace_them(self):
        self.assertIn("so it has happened", self.ok("send_email", to="ada@example.com", subject="x", body="x"))  # no file, nothing to test
        text = self.ok("write_file", path="n.txt", content="x")
        self.assertIn("the tests have to pass first, and they run when a person applies this", text)
        self.assertIsNone(self.real("n.txt"))
        self.ok("write_file", path="bad.txt", content="x")
        self.assertIn("test ! -e bad.txt failed", self.apply()["problems"]["rules"])
        self.assertEqual(self.apply([u["n"] for u in self.changes()["units"] if u["title"] == "Create n.txt"])["problems"], None)
        self.assertEqual(self.real("n.txt"), "x")


class TheGateWithoutAPlan(Rehearsed):
    plan = "free"

    def test_it_says_which_plan(self):
        self.ok("run_program", command="true")
        self.ok("write_file", path="a.txt", content="x")
        self.assertEqual(self.changes()["tests"]["offer"]["plan"], "Pro")
        r = self.api_call("/api/apply", {"ids": ["u1"], "tests": [1]})
        self.assertIn("Applying only what passes the tests comes with the Pro plan", r["problems"]["rules"])
        self.assertIsNone(self.real("a.txt"))
        self.assertEqual(self.apply()["problems"], None)  # without the tests, it goes on as ever


class WithWebsitesNamed(Rehearsed):
    plan = "pro"

    def start(self, extra=()):
        super().start(["--website", "registry.npmjs.org,pypi.org"])

    def test_the_agent_knows_them_and_hears_what_is_refused(self):
        tool = next(t for t in self.client.request("tools/list", {})["tools"] if t["name"] == "run_program")
        self.assertIn("no internet except https to pypi.org, registry.npmjs.org", tool["description"])
        text = self.ok("run_program", command=PY + " -c \"import urllib.request; urllib.request.urlopen('https://evil.example.org', timeout=5)\"")
        self.assertIn("It wanted to reach evil.example.org, which it may not. The user has allowed programs only pypi.org, registry.npmjs.org.", text)
        self.assertEqual(self.changes()["runs"][0]["reached"], [])


class WhatThePlansHave(unittest.TestCase):
    def serve(self, *args, **more):
        tmp = tempfile.mkdtemp(prefix="rehearse-plan-")
        self.addCleanup(shutil.rmtree, tmp, True)
        r = subprocess.run([sys.executable, "-m", "rehearse", "serve", "--workspace", tmp] + list(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           cwd=os.path.dirname(os.path.dirname(os.path.abspath(running.__file__))), env=dict({k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}, REHEARSE_HOME=os.path.join(tmp, "home"), **more),
                           timeout=60)
        return r.stdout.decode("utf-8", "replace")

    def test_without_one_they_are_refused_at_the_start(self):
        self.assertIn("Applying only what passes the tests comes with the Pro plan", self.serve("--tests", "npm test"))
        self.assertIn("On a pull request, make your test workflow a required check", self.serve("--tests", "npm test", GITHUB_ACTIONS="true", GITHUB_RUN_ID="1"))
        self.assertIn("Websites for programs come with the Pro plan", self.serve("--website", "pypi.org"))
        self.assertIn("isn't a website's name", self.serve("--website", "*"))


class SwitchedOff(Rehearsed):
    def start(self, extra=()):
        super().start(["--no-run"])

    def test_then_there_is_no_such_tool(self):
        self.assertNotIn("run_program", [t["name"] for t in self.client.request("tools/list", {})["tools"]])
        self.assertTrue(self.tool("run_program", command="ls")[1])


if __name__ == "__main__":
    unittest.main()
