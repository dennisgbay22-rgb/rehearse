import os, subprocess, sys, tempfile, time
from rehearse import wall
BASE = wall.MAC_RULES
tmp = os.path.realpath(tempfile.mkdtemp(prefix="rehearse-try-")); copy, own = tmp + "/copy", tmp + "/own"; os.mkdir(copy); os.mkdir(own)
def go(command, extra="", seconds=25):
    wall.MAC_RULES = BASE + extra
    ran = wall.run(command, copy, own, copy, seconds=seconds); return ran.code, ran.output.decode("utf-8", "replace").strip()[-600:]
print(subprocess.run(["sw_vers"], capture_output=True, text=True).stdout, flush=True)
DIFF = "diff <(echo 1) <(echo 1) && echo same"
for c in (DIFF, "cat <(echo hi)", "cat < <(echo hi)", "ls -la /dev/fd /dev/fd/", "which diff cat bash python3 git node ruby perl swift clang make", "exec 5<&0; cat /dev/fd/5 < /dev/null; echo $?",
          "python3 -c \"import os; r, w = os.pipe(); print(os.open('/dev/fd/%d' % r, os.O_RDONLY))\"", "echo hi | cat /dev/stdin", "echo hi | cat /dev/fd/0", "echo hi | tee /dev/stderr"):
    print("AS IT IS |", c, "|", go(c), flush=True)
for extra in ('(allow file-read* (subpath "/dev"))', '(allow file-read* file-write* file-ioctl (subpath "/dev/fd"))', '(allow file* file-read* file-write* (subpath "/dev"))', "(allow file-read-data)", "(allow file-read*)",
              "(allow file*)", "(allow system-fcntl)", "(allow file-read* (vnode-type FIFO))", "(allow file-read* (vnode-type CHARACTER-DEVICE))", '(allow file-read* (regex #"/fd/[0-9]+$"))', '(allow file-read* (literal ""))',
              "(allow file-read* (vnode-type SOCKET))", "(allow default)"):
    try: print("WITH", extra, "|", go(DIFF, extra + "\n"), flush=True)
    except Exception as e: print("WITH", extra, "|", type(e).__name__, e, flush=True)
for c in ("git --version", "git init -q x && cd x && git -c user.name=a -c user.email=a@b.c commit -q --allow-empty -m x && git log --oneline", "node -e 'console.log(1+1)'", "npm --version", "ruby -e 'puts 1+1'",
          "perl -e 'print 1+1'", "echo 'int main(){return 0;}' > a.c && clang a.c -o a && ./a && echo built", "echo 'print(1+1)' > a.swift && swift a.swift", "make --version | head -1", "python3 -m venv v && v/bin/python -c 'print(3)'",
          "python3 -c \"import multiprocessing as m; print(sum(m.Pool(2).map(abs, [-1, -2])))\"", "python3 -c 'import tkinter, ssl, sqlite3, ctypes; print(4)'", "java -version 2>&1 | head -1", "go version", "sleep 1 & wait; echo waited",
          "script -q /dev/null echo tty", "open -a TextEdit; osascript -e 'tell app \"Finder\" to get name of startup disk'", "security list-keychains", "defaults read com.apple.finder | head -3", "launchctl list | head -3", "ps ax | head -3", "top -l 1 | head -3"):
    print("PROGRAM |", c, "|", go(c, seconds=90), flush=True)
time.sleep(3)
print(subprocess.run("sudo log show --last 6m --style compact --predicate 'eventMessage CONTAINS \" deny(\"' | sed -E 's/^.*Sandbox: //; s/\\([0-9]+\\)//' | sort | uniq -c | sort -rn | head -120", shell=True, capture_output=True, text=True).stdout, flush=True)
