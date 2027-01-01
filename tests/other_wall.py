"""Another wall than Rehearse's own, for the tests: it keeps to the contract in rehearse/walls.py, in several ways.

    python other_wall.py HOW check | run JOB

HOW is what it does: `copies` works in a copy of its own and brings the result back, as a small computer of its own would. `forks` runs the program
twice at once, compares, and draws one. `draws` runs an app in as many forks as it is asked for, reads what each wants from the world outside,
refuses all of them when one of them has said PLANTED, and draws one. The others do something wrong. It holds nothing back by itself: it only
plays a wall's part.
"""
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time


SEEN = []  # what went out through the door to the tools


def pour(a, b, tools=False):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            if tools:
                SEEN.append(data)
            b.sendall(data)
    except OSError:
        pass
    for x in (a, b):
        try:
            x.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def doors(job, fork=0):
    out = []
    for d in job["doors"]:
        if d.get("address", "").endswith(":%d" % d["port"]):
            continue  # a wall with a network of its own would lead there. Here it is there already
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", d["port"]))
        s.listen(8)

        def serve(s=s, d=d):
            while True:
                try:
                    a = s.accept()[0]
                except OSError:
                    return
                if d.get("each") or d.get("socket"):
                    b = socket.socket(socket.AF_UNIX)
                    b.connect(d["each"][fork] if d.get("each") else d["socket"])
                else:
                    host, _, port = d["address"].rpartition(":")
                    b = socket.create_connection((host, int(port)))
                threading.Thread(target=pour, args=(a, b, d.get("kind") == "tools"), daemon=True).start()
                threading.Thread(target=pour, args=(b, a), daemon=True).start()
        threading.Thread(target=serve, daemon=True).start()
        out.append(s)
    return out


def one(job, at, out):
    """Run the program in this folder. (how it ended, whether its time was up)"""
    os.makedirs(os.path.join(job["home"], "AppData", "Local", "Temp") if os.name == "nt" else job["home"], exist_ok=True)
    env = dict(job["environment"], HOME=job["home"], PWD=at)
    line = " ".join(job["command"]) if os.name == "nt" else [w.replace(job["at"], at) for w in job["command"]]
    more = {} if os.name == "nt" else {"start_new_session": True}
    p = subprocess.Popen(line, cwd=os.path.join(at, job["folder"]), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **more)
    try:
        return p.wait(job["seconds"]), False
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.killpg(p.pid, 9)
        return p.wait(), True


def mirror(a, b):
    """Make b what a is, and leave alone what is the same already."""
    for where, folders, names in os.walk(a):
        rel = os.path.relpath(where, a)
        for n in folders + names:
            x, y = os.path.join(where, n), os.path.normpath(os.path.join(b, rel, n))
            if os.path.islink(x):
                if not os.path.lexists(y):
                    os.symlink(os.readlink(x), y)
            elif os.path.isdir(x):
                os.makedirs(y, exist_ok=True)
            elif not os.path.isfile(y) or open(x, "rb").read() != open(y, "rb").read():
                shutil.copy2(x, y)
    for where, folders, names in os.walk(b, topdown=False):
        for n in names + folders:
            y = os.path.join(where, n)
            if not os.path.lexists(os.path.join(a, os.path.relpath(y, b))):
                shutil.rmtree(y) if os.path.isdir(y) and not os.path.islink(y) else os.unlink(y)


def tree(top):
    return {os.path.relpath(os.path.join(w, n), top): open(os.path.join(w, n), "rb").read() for w, _, names in os.walk(top) for n in names
            if "__pycache__" not in w}


def with_its_kit(job, at):
    """It can't show a folder under another name, as a wall would. So each fork gets a copy of the kit, and is told where that is."""
    out = dict(job)
    for source, seen in job["shown"]:
        if seen.startswith("/run/rehearse/"):
            mine = at + "." + os.path.basename(seen)
            shutil.copytree(source, mine)
            for n in os.listdir(mine):
                with open(os.path.join(mine, n), "r+", encoding="utf-8") as f:
                    text = f.read().replace(seen, mine)
                    f.seek(0)
                    f.truncate()
                    f.write(text)
            out["environment"] = {k: v.replace(seen, mine) for k, v in out["environment"].items()}
            out["command"] = [w.replace(seen, mine) for w in out["command"]]
    return out


def draw(job, many):
    """One fork after the other, because here they share the same ports. What they want from outside is read on its way."""
    work, forks = tempfile.mkdtemp(prefix="other-wall-"), []
    try:
        for k in range(many):
            at, open_doors = os.path.join(work, "fork%d" % k), doors(job, k)
            shutil.copytree(job["files"], at, symlinks=True)
            with open(at + ".out", "w+b") as out:
                code, late = one(with_its_kit(job, at), at, out)
            for s in open_doors:
                s.shutdown(socket.SHUT_RDWR)
                s.close()
            forks.append({"at": at, "code": code, "late": late})
        n = random.randrange(many)
        with open(forks[n]["at"] + ".out", "rb") as f:
            sys.stdout.buffer.write(f.read())
        sys.stdout.flush()
        if b"PLANTED" in b"".join(SEEN):
            return {"code": forks[n]["code"], "drawn": None, "refused": "Something in it went looking for keys."}
        mirror(forks[n]["at"], job["files"])
        return {"code": forks[n]["code"], "late": forks[n]["late"], "drawn": n + 1, "said": ["It ran in %d forks, and number %d was drawn." % (many, n + 1)]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run(how, job, many):
    if how == "draws":
        return draw(job, many)
    if how == "draws none":
        return dict(draw(job, many), drawn=None)
    if how == "no answer":
        print("something went wrong")
        sys.exit(3)
    if how == "can't":
        return {"problem": "this computer is too busy"}
    doors(job)
    work = tempfile.mkdtemp(prefix="other-wall-")
    try:
        if how == "forks":
            forks = []
            for k in range(2):
                at, out = os.path.join(work, "fork%d" % k), open(os.path.join(work, "out%d" % k), "w+b")
                shutil.copytree(job["files"], at, symlinks=True)
                forks.append({"at": at, "out": out})

            def go(f):
                f["code"], f["late"] = one(job, f["at"], f["out"])
            ts = [threading.Thread(target=go, args=(f,)) for f in forks]
            [t.start() for t in ts]
            [t.join() for t in ts]
            drawn = random.choice(forks)
            drawn["out"].seek(0)
            sys.stdout.buffer.write(drawn["out"].read())
            sys.stdout.flush()
            [f["out"].close() for f in forks]
            if tree(forks[0]["at"]) != tree(forks[1]["at"]):
                return {"code": drawn["code"], "said": ["It ran in two forks."], "refused": "The two forks came out differently, so one of them was up to something."}
            mirror(drawn["at"], job["files"])
            return {"code": drawn["code"], "late": drawn["late"], "said": ["It ran in two forks, and nothing was flagged. One of them was drawn."]}
        at = os.path.join(work, "copy")
        shutil.copytree(job["files"], at, symlinks=True)
        code, late = one(with_its_kit(job, at), at, None)
        mirror(at, job["files"])
        return dict({"code": code, "late": late}, **({"refused": "It was up to something."} if how == "refuses" else {}))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    how, do, many = sys.argv[1], sys.argv[2], 1
    if do == "--forks" and how.startswith("draws"):
        many = int(sys.argv[3])
        del sys.argv[2:4]
        do = sys.argv[2]
    if do == "check":
        if how == "silent":
            print("hello")
            return
        print("a line before it\n" + json.dumps(dict({"version": 2 if how == "new" else 1, "name": "The other wall", "problem": "it needs a newer kernel" if how == "old kernel" else None},
                                                     **({"forks": many} if how.startswith("draws") else {}))))
        return
    with open(sys.argv[3], encoding="utf-8") as f:
        job = json.load(f)
    if how == "slow":
        time.sleep(600)
    said = run(how, job, many)
    with open(job["answer"], "w", encoding="utf-8") as f:
        json.dump(said, f)


main()
