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
OPS = "file-ioctl file-fsctl file-search file-clone file-link file-issue-extension file-mknod file-write* file-write-data file-write-create file-write-unlink file-write-xattr file-write-flags file-write-mode file-write-owner file-write-setugid file-write-times file-write-mount file-write-umount file-test-existence file-chroot file-revoke file-mount file-mount-update file-unmount file-mount* file-lock file-read-xattr file-map-executable system-fsctl system-fcntl system-info process-info* process-codesigning* syscall-unix".split()
for op in OPS + ["file-read* file-write*", "file-read* file-write* file-ioctl", "file-read* file-write* file-ioctl file-fsctl file-link file-issue-extension file-mknod file-search file-clone"]:
    try: print("WITH", op, "|", go(DIFF, "(allow %s)\n" % op), flush=True)
    except Exception as e: print("WITH", op, "|", type(e).__name__, e, flush=True)
fs = subprocess.Popen("sudo fs_usage -w -f filesys diff > /tmp/fs.txt 2>&1", shell=True); time.sleep(4)
print("WATCHED", go(DIFF), go("diff a b; ls -la $TMPDIR; echo $TMPDIR; getconf DARWIN_USER_TEMP_DIR; echo a > a; echo b > b; diff a b"), flush=True); time.sleep(3); subprocess.run("sudo pkill fs_usage; sleep 1; grep -v 'CACHE_HIT\\|/usr/lib\\|dyld' /tmp/fs.txt | tail -70 | cut -c1-230", shell=True)
for c in ("git --version", "git init -q x && cd x && git -c user.name=a -c user.email=a@b.c commit -q --allow-empty -m x && git log --oneline", "node -e 'console.log(1+1)'", "npm --version", "ruby -e 'puts 1+1'",
          "perl -e 'print 1+1'", "echo 'int main(){return 0;}' > a.c && clang a.c -o a && ./a && echo built", "echo 'print(1+1)' > a.swift && swift a.swift", "make --version | head -1", "python3 -m venv v && v/bin/python -c 'print(3)'",
          "python3 -c \"import multiprocessing as m; print(sum(m.Pool(2).map(abs, [-1, -2])))\"", "python3 -c 'import tkinter, ssl, sqlite3, ctypes; print(4)'", "java -version 2>&1 | head -1", "go version", "sleep 1 & wait; echo waited",
          "script -q /dev/null echo tty", "open -a TextEdit; osascript -e 'tell app \"Finder\" to get name of startup disk'", "security list-keychains", "defaults read com.apple.finder | head -3", "launchctl list | head -3", "ps ax | head -3", "top -l 1 | head -3"):
    print("PROGRAM |", c, "|", go(c, seconds=90), flush=True)
time.sleep(3)
print(subprocess.run("sudo log show --last 6m --style compact --predicate 'eventMessage CONTAINS \" deny(\"' | sed -E 's/^.*Sandbox: //; s/\\([0-9]+\\)//' | sort | uniq -c | sort -rn | head -120", shell=True, capture_output=True, text=True).stdout, flush=True)
