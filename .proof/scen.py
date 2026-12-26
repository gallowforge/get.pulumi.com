#!/usr/bin/env python3
"""Complete runs: the script on master against the script with the brace group.
Each scenario runs in dash, bash --posix and bash, piped (`sh -s -- args`) and as a file (`sh install.sh args`).
Compared: exit code, stdout, stderr, and every file left in $HOME (path, mode, content).
Runs only inside the sandbox (box.sh), or on a throwaway GitHub Actions runner (CUTS_ON_CI=1, shell `sh`)."""
import sys, os, subprocess, tempfile, shutil, re, hashlib, json
CI = os.environ.get("CUTS_ON_CI") == "1" and os.environ.get("GITHUB_ACTIONS") == "true"
assert os.environ.get("INBOX") == "1" or CI, "sandbox or CI runner only"
ROOT = os.environ.get("CUTS_ROOT", "/s"); WORK = os.environ.get("CUTS_WORK", "/w"); MOCK = os.environ.get("CUTS_MOCK", "/mock")
SHELLS = {"sh": ["sh"]} if CI else {"dash": ["/s/tools/dash"], "bash-posix": ["bash", "--posix"], "bash": ["bash"]}
OLD, NEW = ROOT + "/in/install-master.sh", ROOT + "/in/install-fix.sh"
BASE = MOCK + ":/usr/bin:/bin"
# a PATH folder with everything the script needs except gh, for the "PR build, without token" case
NOGH = WORK + "/nogh"; os.makedirs(NOGH, exist_ok=True)
for t in "sh bash mktemp tar gzip cp mv rm mkdir grep basename dirname sed find unzip jq printf cat env".split():
    w = shutil.which(t, path="/usr/bin:/bin")
    if w and not os.path.exists(NOGH + "/" + t): os.symlink(w, NOGH + "/" + t)

def fake(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write("#!/bin/sh\necho " + text + "\n"); os.chmod(path, 0o755)

# pre-steps get the home folder
def bashrc(h): open(h + "/.bashrc", "w").write("# existing bashrc\n")
def bash_profile(h): open(h + "/.bash_profile", "w").write("# existing bash_profile\n")
def zshrc(h): open(h + "/.zshrc", "w").write("# existing zshrc\n")
def zdotdir(h): os.mkdir(h + "/zd"); open(h + "/zd/.zshrc", "w").write("# existing zshrc in ZDOTDIR\n")
def marker(h): open(h + "/.bashrc", "w").write("# existing bashrc\n\n# add Pulumi to the PATH\nexport PATH=$PATH:/somewhere/else\n")
def existing(h): fake(h + "/.pulumi/bin/pulumi", "v3.1.0"); fake(h + "/.pulumi/bin/pulumi-old-plugin", "old"); fake(h + "/.pulumi/bin/keep-me", "kept")
def bin_is_dir(h): os.makedirs(h + "/.pulumi/bin/pulumi")
def other(h): fake(h + "/other/pulumi", "v3.0.0")
def npm(h): fake(h + "/proj/node_modules/.bin/pulumi", "v3.0.0")

S = [  # name, args, extra env, pre-steps
 ("default (latest version)", [], {}, [bashrc]),
 ("--version 3.100.0", ["--version", "3.100.0"], {}, [bashrc]),
 ("--version latest", ["--version", "latest"], {}, [bashrc]),
 ("--version dev", ["--version", "dev"], {}, [bashrc]),
 ("--silent", ["--silent"], {}, [bashrc]),
 ("--install-root", ["--install-root", "{H}/opt/pulumi"], {}, [bashrc]),
 ("--no-edit-path", ["--no-edit-path"], {}, [bashrc]),
 ("all four options", ["--version", "3.100.0", "--install-root", "{H}/opt/p", "--no-edit-path", "--silent"], {}, [bashrc]),
 ("unknown option", ["--nope"], {}, [bashrc]),
 ("--version without a value", ["--version"], {}, [bashrc]),
 ("upgrade of an existing install", [], {}, [bashrc, existing]),
 ("bin/pulumi is a directory", [], {}, [bashrc, bin_is_dir]),
 ("another pulumi on PATH", [], {"PATH": "{H}/other:" + BASE}, [bashrc, other]),
 ("npm shim of pulumi on PATH", [], {"PATH": "{H}/proj/node_modules/.bin:" + BASE}, [bashrc, npm]),
 ("GitHub download fails, fallback works", [], {"MOCK_GHFAIL": "1"}, [bashrc]),
 ("every download fails", [], {"MOCK_NODL": "1"}, [bashrc]),
 ("every download fails, --silent", ["--silent"], {"MOCK_NODL": "1"}, [bashrc]),
 ("latest-version lookup fails", [], {"MOCK_NOLATEST": "1"}, [bashrc]),
 ("latest-dev-version lookup fails", ["--version", "dev"], {"MOCK_NOLATEST": "1"}, [bashrc]),
 ("unsupported OS", [], {"MOCK_OS": "FreeBSD"}, [bashrc]),
 ("unsupported CPU", [], {"MOCK_ARCH": "riscv64"}, [bashrc]),
 ("macOS arm64, .bash_profile and .bashrc", [], {"MOCK_OS": "Darwin", "MOCK_ARCH": "arm64"}, [bashrc, bash_profile]),
 ("Linux aarch64", [], {"MOCK_ARCH": "aarch64"}, [bashrc]),
 ("zsh with .zshrc", [], {"SHELL": "/bin/zsh"}, [zshrc]),
 ("zsh with ZDOTDIR", [], {"SHELL": "/bin/zsh", "ZDOTDIR": "{H}/zd"}, [zdotdir]),
 ("bash with only .bash_profile", [], {}, [bash_profile]),
 ("fish (no profile file is edited)", [], {"SHELL": "/usr/bin/fish"}, []),
 ("PATH line already in .bashrc", [], {}, [marker]),
 ("old archive layout (pulumi/bin)", [], {"MOCK_TARBALL": "pulumi-oldformat.tar.gz"}, [bashrc]),
 ("archive is not a tar file", [], {"MOCK_TARBALL": "broken.tar.gz"}, [bashrc]),
 ("PR build, with token", ["--version", "pr#123"], {"GITHUB_TOKEN": "x"}, [bashrc]),
 ("PR build, without token", ["--version", "pr#123"], {"PATH": MOCK + ":" + NOGH}, [bashrc]),
]

# names made by mktemp: GNU replaces the Xs and honours $TMPDIR (.../tmp/); BSD (macOS) keeps the Xs, appends a
# random part and prefers the per-user temp folder (/var/folders/.../T/) over $TMPDIR
RND = re.compile(r"((?:tmp|T)/pulumi(?:\.tar\.gz)?(?:\.zip)?)(?:\.XXXXXXXXXX)?\.[A-Za-z0-9]{6,12}")
def norm(b, h, script):
    t = b.decode("utf-8", "replace").replace(h, "H").replace(script, "SCRIPT")
    t = RND.sub(r"\1.RANDOM", t)
    return re.sub(r"(line |: )\d+", r"\1N", t)

def tree(h):
    out = []
    for d, ds, fs in os.walk(h):
        ds.sort()
        for n in sorted(fs + [x for x in ds if os.path.islink(os.path.join(d, x))]):
            p = os.path.join(d, n); rel = RND.sub(r"\1.RANDOM", os.path.relpath(p, h))
            body = open(p, "rb").read().replace(h.encode(), b"H") if os.path.isfile(p) else b""
            out.append((rel, oct(os.lstat(p).st_mode & 0o7777), hashlib.sha256(body).hexdigest()[:16]))
        for n in ds:
            if not os.listdir(os.path.join(d, n)): out.append((RND.sub(r"\1.RANDOM", os.path.relpath(os.path.join(d, n), h)) + "/", "dir", ""))
    return sorted(out)

def run(script, shell, mode, args, extra, pre):
    h = tempfile.mkdtemp(dir=WORK); os.mkdir(h + "/tmp")
    for p in pre: p(h)
    env = {"HOME": h, "PATH": BASE, "TERM": "dumb", "TMPDIR": h + "/tmp", "SHELL": "/bin/bash"}
    env.update({k: v.replace("{H}", h) for k, v in extra.items()})
    args = [a.replace("{H}", h) for a in args]
    if mode == "pipe": r = subprocess.run(SHELLS[shell] + ["-s", "--"] + args, input=open(script, "rb").read(), capture_output=True, env=env, cwd=h, timeout=60)
    else: r = subprocess.run(SHELLS[shell] + [script] + args, stdin=subprocess.DEVNULL, capture_output=True, env=env, cwd=h, timeout=60)
    res = (r.returncode, norm(r.stdout, h, script), norm(r.stderr, h, script), tree(h)); shutil.rmtree(h)
    return res

bad = 0; n = 0; log = []
for name, args, extra, pre in S:
    line = f"{name:40}"
    for shell in SHELLS:
        for mode in ("pipe", "file"):
            a = run(OLD, shell, mode, args, extra, pre); b = run(NEW, shell, mode, args, extra, pre); n += 1
            same = a == b; bad += not same
            line += f" {shell[:5]}/{mode}:exit {a[0]} {'same' if same else 'DIFFERENT'} |"
            log.append({"scenario": name, "shell": shell, "mode": mode, "same": same, "old": a, "new": b})
            if not same: print("DIFFERENT", name, shell, mode, "\n  old:", a, "\n  new:", b)
    print(line)
json.dump(log, open(os.environ.get("CUTS_OUT", "/o") + "/scen.json", "w"), indent=1)
print(f"{len(S)} scenarios x {len(SHELLS)} shells x 2 ways = {n} comparisons; differences: {bad}")
# pipe against file, per script: shows that nothing the script starts reads the rest of the script from stdin
d = 0
for name, args, extra, pre in S:
    for shell in SHELLS:
        for script in (OLD, NEW):
            a = run(script, shell, "pipe", args, extra, pre); b = run(script, shell, "file", args, extra, pre)
            if (a[0], a[1], a[3]) != (b[0], b[1], b[3]): d += 1; print("PIPE != FILE", name, shell, script, "\n  pipe:", a, "\n  file:", b)
print(f"piped against run as a file (exit code, stdout, files), per script: differences: {d}")
