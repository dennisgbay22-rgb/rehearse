"""A throwaway Postgres for the tests: REHEARSE_TEST_POSTGRES if set (CI uses service containers), otherwise a temporary
cluster from the Postgres programs on this computer (PGBIN, as GitHub's Windows machines have it, or the usual places), with
SCRAM passwords and TLS. `url` is None if there is neither."""
import glob
import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid

PASSWORD = "rehearse-test-pw"


def _bin(name):
    if os.environ.get("PGBIN"):
        return shutil.which(name, path=os.environ["PGBIN"])
    found = shutil.which(name)
    if found:
        return found
    for path in sorted(glob.glob("/usr/lib/postgresql/*/bin/" + name) + glob.glob("/opt/homebrew/opt/postgresql*/bin/" + name), reverse=True):
        return path
    return None


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self):
        self.url = os.environ.get("REHEARSE_TEST_POSTGRES")
        self.proc, self.dir, self.tls, self.mine = None, None, False, False
        if self.url:
            return
        initdb, postgres = _bin("initdb"), _bin("postgres")
        if not (initdb and postgres):
            return
        as_user = []
        if os.name == "posix" and os.geteuid() == 0:  # Postgres refuses to run as root
            if not shutil.which("runuser"):
                return
            as_user = ["runuser", "-u", "postgres", "--"]
        if os.name == "nt":  # Postgres gives up an administrator's rights there, and then can't open a folder that mkdtemp keeps to this user
            base = tempfile.gettempdir()
            if not base.isascii():  # nor can Postgres itself live in every folder there; the tests, and Rehearse, do
                base = os.environ.get("RUNNER_TEMP") or os.environ.get("PUBLIC") or base
            self.dir = os.path.join(base, "rehearse-pg-" + uuid.uuid4().hex)
            os.mkdir(self.dir)
        else:
            self.dir = tempfile.mkdtemp(prefix="rehearse-pg-")
        self.mine = True  # its settings are known: it has TLS, and passwords are SCRAM
        data, sock = os.path.join(self.dir, "data"), os.path.join(self.dir, "sock")
        os.makedirs(sock)
        pw = os.path.join(self.dir, "pw")
        with open(pw, "w") as f:
            f.write(PASSWORD + "\n")
        if as_user:
            shutil.chown(self.dir, "postgres")
            shutil.chown(sock, "postgres")
            shutil.chown(pw, "postgres")
        made = subprocess.run(as_user + [initdb, "-D", data, "-U", "rehearse", "--pwfile", pw, "--auth-host=scram-sha-256",
                                         "--auth-local=trust", "-E", "UTF8", "--no-locale"], capture_output=True)
        if made.returncode:
            raise RuntimeError("initdb: " + (made.stdout + made.stderr).decode("utf-8", "replace")[-1500:])
        key, cert = os.path.join(data, "server.key"), os.path.join(data, "server.crt")
        ssl_opts = []
        if shutil.which("openssl") and subprocess.run([
                "openssl", "req", "-new", "-x509", "-nodes", "-days", "2", "-newkey", "rsa:2048", "-sha384", "-subj", "/CN=localhost",
                "-addext", "subjectAltName=DNS:localhost", "-keyout", key, "-out", cert], capture_output=True).returncode == 0:
            shutil.copyfile(cert, os.path.join(self.dir, "ca.pem"))
            self.certificate = os.path.join(self.dir, "ca.pem")
            os.chmod(key, 0o600)
            if as_user:
                shutil.chown(key, "postgres")
                shutil.chown(cert, "postgres")
            ssl_opts = ["-c", "ssl=on"]
        with open(os.path.join(data, "pg_hba.conf"), "a") as f:
            f.write("host all md5user 127.0.0.1/32 md5\n")
        self.port, self.data, self.sock = _free_port(), data, sock
        options = ["-c", "listen_addresses=127.0.0.1", "-c", "fsync=off"] + ssl_opts
        if os.name == "nt":  # there, pg_ctl starts it without the rights of an administrator, which it refuses to run with
            self.ctl = _bin("pg_ctl")
            subprocess.run([self.ctl, "-D", data, "-w", "-l", os.path.join(self.dir, "log"), "-o", " ".join(["-p", str(self.port)] + options),
                            "start"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        else:
            self.proc = subprocess.Popen(as_user + [postgres, "-D", data, "-p", str(self.port), "-k", sock] + options,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    break
            except OSError:
                time.sleep(0.2)
        time.sleep(0.5)
        self.url = "postgres://rehearse:%s@127.0.0.1:%d/postgres" % (PASSWORD, self.port)
        self.tls = bool(ssl_opts)

    def stop(self):
        if self.mine and os.name == "nt":
            subprocess.run([self.ctl, "-D", self.data, "-m", "immediate", "stop"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
