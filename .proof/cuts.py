#!/usr/bin/env python3
"""Every prefix of dist/install.sh, byte by byte, piped into a shell as `curl | sh` does.
Runs only inside the sandbox (box.sh), or on a throwaway GitHub Actions runner (CUTS_ON_CI=1).

usage: cuts.py <script> <shell: dash|bash-posix|bash|sh> <out.json>

For every cut it records the exit code and what was left behind:
  installed      $HOME/.pulumi/bin/pulumi exists
  partial        $HOME/.pulumi exists but bin/pulumi does not (half-unpacked)
  profile        the PATH line was added to $HOME/.bashrc
  temp           files left in $TMPDIR
  said_done      the script printed "Pulumi is now installed"
  apology        the script's own EXIT trap printed its "something might have gone wrong" text
  syntax         the shell reported a syntax error (bash words an unclosed quote as "unexpected EOF")
"""
import sys, os, subprocess, tempfile, shutil, json, collections, concurrent.futures as f
assert os.environ.get("INBOX") == "1" or (os.environ.get("CUTS_ON_CI") == "1" and os.environ.get("GITHUB_ACTIONS") == "true"), "sandbox or CI runner only"
WORK = os.environ.get("CUTS_WORK", "/w"); MOCK = os.environ.get("CUTS_MOCK", "/mock")
SHELLS = {"dash": ["/s/tools/dash"], "bash-posix": ["bash", "--posix"], "bash": ["bash"], "sh": ["sh"]}
src = open(sys.argv[1], "rb").read(); shell = sys.argv[2]; outp = sys.argv[3]
BASHRC = b"# existing bashrc\n"

def one(n):
    h = tempfile.mkdtemp(dir=WORK); os.mkdir(h + "/tmp")
    open(h + "/.bashrc", "wb").write(BASHRC)
    env = {"HOME": h, "PATH": MOCK + ":/usr/bin:/bin", "TERM": "dumb", "TMPDIR": h + "/tmp", "SHELL": "/bin/bash"}
    try:
        try:
            r = subprocess.run(SHELLS[shell] + ["-s", "--"], input=src[:n], capture_output=True, timeout=30, env=env, cwd=h)
            rc, out, err = r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired:
            rc, out, err = 999, b"", b"TIMEOUT"
        both = out + err
        return {
            "n": n, "rc": rc,
            "installed": os.path.isfile(h + "/.pulumi/bin/pulumi"),
            "partial": os.path.exists(h + "/.pulumi") and not os.path.isfile(h + "/.pulumi/bin/pulumi"),
            "profile": open(h + "/.bashrc", "rb").read() != BASHRC,
            "temp": sorted(".".join(x.split(".")[:-1]) for x in os.listdir(h + "/tmp")),
            "said_done": b"Pulumi is now installed" in both,
            "apology": b"something might have gone wrong" in both,
            "syntax": b"yntax error" in both or b"unexpected EOF" in both,
            "tail": both[-240:].decode("utf-8", "replace"),
        }
    finally:
        shutil.rmtree(h, ignore_errors=True)

with f.ThreadPoolExecutor(int(os.environ.get("CUTS_THREADS", "6"))) as x:
    R = list(x.map(one, range(1, len(src) + 1)))
json.dump(R, open(outp, "w"))

def left(r):
    if r["installed"]:
        s = "installed"
        s += ", PATH line added" if r["profile"] else ", PATH line not added"
        s += ", said done" if r["said_done"] else ", no closing message"
    elif r["partial"]:
        s = "half-unpacked ~/.pulumi"
    else:
        s = "nothing installed"
        if r["profile"]: s += ", PATH line added"
    if r["temp"]: s += ", temp file left"
    return s

cuts = R[:-1]
print(f"{os.path.basename(sys.argv[1])} piped into {' '.join(SHELLS[shell])}: {len(src)} bytes, {len(cuts)} cuts")
four = collections.Counter((("exit 0" if r["rc"] == 0 else "error"), ("installed" if r["installed"] else "not installed")) for r in cuts)
for k in (("exit 0", "not installed"), ("error", "installed"), ("exit 0", "installed"), ("error", "not installed")):
    print(f"  {four.get(k, 0):6}  {k[0]}, {k[1]}")
print("  by what was left behind:")
c = collections.Counter((("exit 0" if r["rc"] == 0 else "error"), left(r), ("shell syntax error" if r["syntax"] else ("installer's own error text" if r["apology"] else ("other message" if r["rc"] else "")))) for r in cuts)
for k, v in sorted(c.items()):
    print(f"  {v:6}  {k[0]:6} | {k[1]} | {k[2]}")
w = R[-1]
print(f"  whole script: exit {w['rc']}, {left(w)}")
