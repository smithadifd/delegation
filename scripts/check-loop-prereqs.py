#!/usr/bin/env python3
"""Say which prerequisites of the loop this account has, and change nothing.

    check-loop-prereqs.py --github-account NAME --target-repo OWNER/NAME
    check-loop-prereqs.py --help

Each option is given at most once, as two arguments. Any other command line is
refused with exit 2 before anything is probed. Without one of the two options
the GitHub check is a GAP, never a PASS on whatever account is logged in.

One line is printed per check, always all of them and in this order:
``PASS|GAP|NOTE <check>: <text>``. The eighth line is always
``NOT CHECKED: launcher config files``: this command does not look for them.
(The second-family check runs the script that reads one of them, the engine
declaration. The others stay unchecked.) Where a PASS has a limit that is easy
to miss, its line names it. A NOTE is about something the loop runs without.
Exit 0 means no GAP and 1 means at least one. The text is fixed: no probe output
and no input value is printed.

PASS means the named thing was established. A probe that is missing, fails,
takes too long or prints something not recognised is a GAP.

Nothing is installed, logged in to or configured, no model is called, and no
file is left behind (the one write is Python's own: ``tempfile.gettempdir()``,
asked for one of the temporary roots, makes and removes a small file there).
Each probe has no input and no terminal, and is stopped at a time limit.

This file runs on an older python3 than the lanes need, so that it can report
that one. Keep its syntax and its standard-library calls to Python 3.7.
"""
import sys

sys.dont_write_bytecode = True

import ast  # noqa: E402
import collections  # noqa: E402
import errno  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import pwd  # noqa: E402
import re  # noqa: E402
import select  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

CHECKOUT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
GATE = os.path.join(CHECKOUT, "skills", "_lib", "review_gate")
GATE_RUNTIME = os.path.join(GATE, "ledger_runtime.py")
TEMP_ROOTS = os.path.join(GATE, "data", "temp-roots.txt")
SANDBOX_ROOTS = os.path.join(GATE, "data", "sandbox-roots.txt")
HOOK_PREREQ = os.path.join(CHECKOUT, "skills", "orchestrate", "managed_hook_prereq.py")
LANE_ENGINE = os.path.join(CHECKOUT, "scripts", "lane_engine.py")
HARNESS_PATHS = os.path.join(CHECKOUT, "skills", "session-handoff", "harness_paths.py")

USAGE = "usage: check-loop-prereqs.py [--github-account NAME] [--target-repo OWNER/NAME] | --help"
ACCOUNT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}/(?!\.{1,2}\Z)[A-Za-z0-9._-]{1,100}")

PASS, GAP, NOTE, NOT_CHECKED = "PASS", "GAP", "NOTE", "NOT CHECKED"
Result = collections.namedtuple("Result", "status check text")

TOOLS = ("bash", "git", "gh", "claude", "codex", "omp", "python3")
PROBE_SECONDS = 30
OUTPUT_LIMIT = 1 << 20
FILE_LIMIT = 1 << 20
WALK_SECONDS = 30
READY = b"ready\n"
# The version README.md states, and the call that is the reason for it.
PYTHON_PROBE = (
    "import os, sys\n"
    "print('ready' if sys.version_info >= (3, 13) and hasattr(os, 'waitid') else 'old')\n"
)
YAML_PROBE = (
    "import yaml\n"
    "print('ready' if yaml.safe_load('a: [1]') == {'a': [1]} else 'other')\n"
)
CODEX_POOL = re.compile("Openai Codex \u2014 [1-9][0-9]* account")
ADAPTER_VERIFIED = re.compile(rb"lane_engine=ok adapter=/[^\n]* revision=[0-9a-f]{40}\n")
SQLITE_HEADER = b"SQLite format 3\x00"
# A path that is not there. Any other failure to look is an error.
ABSENT = (errno.ENOENT, errno.ENOTDIR)

NOT_ABSOLUTE = "LEDGER_DB is not an absolute path"
IN_TEMP_ROOT = "LEDGER_DB is under a temporary root"
TEMP_ROOT_UNKNOWN = "whether LEDGER_DB is under a temporary root could not be read"
IN_GIT_TREE = "LEDGER_DB is inside a git tree"
GIT_TREE_UNKNOWN = "whether LEDGER_DB is inside a git tree could not be read"

# The names and forms the review gate's store.py and ledger_records.py use.
LANE_ROOTS = "lane-roots.tsv"
LANE_ROOTS_HEADER = "path\trepo\tbranch\tcreated_at"
LANE_SETTINGS = ".settings.json"
SECOND_FAMILIES = ("anthropic", "openai", "google")

# Why the review gate refuses a folder or a file, one text per rule.
RELATIVE = "is not named by an absolute path"
NO_FOLDER = "is not a folder that can be looked at"
IS_LINK = "is a symbolic link"
HAND_BACK = "is, is inside or holds a hand-back folder"
OMP_FOLDER = "is, is inside or holds an .omp folder"
GIT_TREE = "is inside or holds a git tree"
GIT_FOLDER = "is inside or holds a git directory"
LANE_ROOT = "overlaps a lane root"
LANE_WRITABLE = "overlaps a folder that a lane settings file lets a lane write"
NOT_PRIVATE = "is not this account's own, or others can write to it"
TEMP_ROOT = "overlaps a temporary root"
SANDBOX_ROOT = "overlaps a folder that the Claude sandbox lets every lane write"
LOOKUP_FAILED = "could not be looked at in full"
NOT_REGULAR = "is not a regular file"
SECOND_NAME = "has a second hard link"

NOT_A_PLUGIN = "ledger on PATH is not from an installed ledger-hooks plugin"
UNACCEPTED = "the review gate does not accept the version of the ledger-hooks plugin"

# What the review gate can still refuse and this command does not see.
PACKAGE_LIMIT = "(version read as text; the gate also runs the package, not done here)"
DOCUMENTS_LIMIT = "documents folder: NOT CHECKED"
HEADER_LIMIT = "(database header read only; contents not checked by this script)"

# What a PASS of the other checks does not show.
TOKEN_LIMIT = "(the token's own scope is not checked)"
HOOK_LIMIT = ("(whether the hook fires, another project's settings and unattended runs are not "
              "checked)")
ADAPTER_LIMIT = ("(no engine was started: its version, its login, the further checks that a launch "
                 "makes and whether a review works are not checked)")
ROOT_LIMIT = ("(the memory index, the close's report folder and what the files hold are not "
              "checked)")

# The files harness_paths.py names that an attended loop runs without, by key.
# The close creates the needs-you file, and only the headless push gate reads the
# decision record. Seats are told to read the model-routing file.
OPTIONAL_PATHS = {
    "sot_path": "the wave file",
    "calibration_sot": "the calibration file",
    "needs_you_path": "the needs-you file",
    "autonomy_adr": "the autonomy decision record",
    "model_routing_standard": "the model-routing file that seats are told to read",
}
TRUST_PATHS = ("trust_ladder_standard", "trust_grants_standard")

# The folder under the home folder that the loop's text names.
LOOP_FOLDER = "claude-toolkit"
LOOP_TEXT = "the loop's text names the fixed folder ~/claude-toolkit, "


# --- probes ---------------------------------------------------------------

def find_tool(name):
    """The absolute path of a tool on PATH, or None.

    A hit through an empty or relative PATH entry depends on the folder the
    command runs in, so it establishes nothing.
    """
    found = shutil.which(name, path=os.environ.get("PATH", ""))
    return found if found and os.path.isabs(found) else None


def run_probe(argv, environment=None):
    """(exit status, output) of one bounded, non-interactive command, or None.

    The probe has a session of its own, so it has no terminal to ask on, and a
    probe that is stopped takes the processes it started with it. The time
    limit covers the output too: a leftover process holding it open cannot
    make this wait longer.
    """
    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd="/", env=environment,
            start_new_session=True)
    except (OSError, ValueError):
        return None
    deadline = time.monotonic() + PROBE_SECONDS
    chunks, size, finished = [], 0, False
    try:
        descriptor = process.stdout.fileno()
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([descriptor], [], [], left)[0]:
                return None
            chunk = os.read(descriptor, 1 << 16)
            if not chunk:
                break
            size += len(chunk)
            if size > OUTPUT_LIMIT:
                return None
            chunks.append(chunk)
        status = process.wait(timeout=max(0.1, deadline - time.monotonic()))
        finished = True
        return status, b"".join(chunks)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        if not finished:
            # Not waited for yet, so the group id is still this probe's.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        process.stdout.close()


def quiet_environment(**extra):
    """This environment, with the probed tools told not to prompt or update."""
    environment = dict(os.environ)
    environment.update(NO_COLOR="1", GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1",
                       DISABLE_AUTOUPDATER="1")
    environment.update(extra)
    return environment


def output_of(tool, *arguments):
    """The output of a tool on PATH that exited 0, or None."""
    path = find_tool(tool)
    if path is None:
        return None
    done = run_probe([path] + list(arguments), quiet_environment())
    return done[1] if done is not None and done[0] == 0 else None


def output_of_own(script, *arguments):
    """The output of a script of this checkout that exited 0, or None.

    Run by the python3 on PATH, as the loop runs it. The environment is passed
    on as it is: the script judges it.
    """
    python = find_tool("python3")
    done = None if python is None else run_probe([python, "-I", "-B", script] + list(arguments))
    return done[1] if done is not None and done[0] == 0 else None


def json_object(data):
    """The JSON object in ``data``, or an empty one when it is anything else."""
    if data is None:
        return {}
    try:
        value = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def read_regular(path):
    """The bytes of a small regular file. Raises OSError or ValueError."""
    # Looked at before it is opened: opening a device or a pipe can act on it.
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise ValueError("not a regular file")
    with open(path, "rb") as handle:
        data = handle.read(FILE_LIMIT + 1)
    if len(data) > FILE_LIMIT:
        raise ValueError("too large")
    return data


def read_unlinked(path):
    """``read_regular`` for a file that must not be a symbolic link itself."""
    if stat.S_ISLNK(os.lstat(path).st_mode):
        raise ValueError("a symbolic link")
    return read_regular(path)


def verdict(check, passed, gaps):
    """GAP with every reason found, or PASS when there is none."""
    return Result(GAP, check, "; ".join(gaps)) if gaps else Result(PASS, check, passed)


# --- checks 1 to 4 --------------------------------------------------------

def python_ready(probe):
    return output_of("python3", "-I", "-B", "-c", probe) == READY


def check_tools():
    gaps = ["%s is not on PATH" % name for name in TOOLS if find_tool(name) is None]
    if find_tool("python3") is not None and not python_ready(PYTHON_PROBE):
        gaps.append("python3 on PATH is not 3.13 or later with os.waitid")
    return verdict("tools", "bash, git, gh, claude, codex, omp and python3 are on PATH, and "
                   "python3 is 3.13 or later with os.waitid", gaps)


def check_yaml():
    gaps = [] if python_ready(YAML_PROBE) else ["python3 -I cannot import PyYAML"]
    return verdict("pyyaml", "python3 -I imports PyYAML", gaps)


def git_setting(name):
    """True when git has a value for ``name`` outside any repository.

    A value set only inside this checkout would not serve a commit in another
    one. So git runs at the filesystem root (as every probe does), and no
    variable may point it at a repository or hand it a setting.
    """
    path = find_tool("git")
    if path is None:
        return False
    keep = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_") or key in keep}
    done = run_probe([path, "config", "--get", name], environment)
    return done is not None and done[0] == 0 and bool(done[1].strip())


def check_github(account, repository):
    gaps = []
    if account is None:
        gaps.append("--github-account was not given")
    else:
        login = json_object(output_of("gh", "api", "--hostname", "github.com", "user")).get("login")
        if not isinstance(login, str) or login.lower() != account.lower():
            gaps.append("gh is not logged in as the account given")
    if repository is None:
        gaps.append("--target-repo was not given")
    else:
        found = json_object(output_of("gh", "api", "--hostname", "github.com", "repos/" + repository))
        name, permissions = found.get("full_name"), found.get("permissions")
        # An archived repository still reports the permission, but takes no write.
        if not (isinstance(name, str) and name.lower() == repository.lower()
                and isinstance(permissions, dict) and permissions.get("push") is True
                and found.get("archived") is False):
            gaps.append("write permission on the target repository is not shown")
    if not git_setting("user.name"):
        gaps.append("git has no user.name outside a repository")
    if not git_setting("user.email"):
        gaps.append("git has no user.email outside a repository")
    # GitHub reports what the account may do, whatever the token is limited to.
    return verdict("github", "gh is logged in as the account given, the account can write to the "
                   "target repository " + TOKEN_LIMIT + ", and git has a user name and email", gaps)


def codex_pool(data):
    if data is None:
        return False
    try:
        lines = data.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        return False
    return any(CODEX_POOL.match(line) for line in lines)


def check_logins():
    gaps = []
    if output_of("codex", "login", "status") is None:
        gaps.append("codex does not report a login")
    if json_object(output_of("claude", "auth", "status")).get("loggedIn") is not True:
        gaps.append("claude does not report a login")
    if not codex_pool(output_of("omp", "usage")):
        gaps.append("omp does not show a Codex pool")
    return verdict("logins", "codex and claude report a login, and omp shows a Codex pool", gaps)


# --- where the review gate lets a folder be -------------------------------

def lineage(path):
    """``path``, then each folder above it as spelled, up to the root."""
    found = [path]
    while os.path.dirname(path) != path:
        path = os.path.dirname(path)
        found.append(path)
    return found


def identity(path):
    """(device, inode) of what ``path`` names, or None when nothing is there."""
    try:
        status = os.stat(path)
    except OSError as error:
        if error.errno in ABSENT:
            return None
        raise
    return status.st_dev, status.st_ino


def private(status):
    return status.st_uid == os.getuid() and not status.st_mode & 0o022


def marked(folders, *names):
    """True when one of ``folders`` holds all of ``names``. Raises OSError."""
    for each in folders:
        try:
            for name in names:
                os.lstat(os.path.join(each, name))
        except OSError as error:
            if error.errno in ABSENT:
                continue
            raise
        return True
    return False


def registry_roots(path):
    """The roots a ``lane-roots.tsv`` lists. Raises OSError or ValueError."""
    lines = read_unlinked(path).decode("utf-8").splitlines()
    rows = [line.split("\t") for line in lines[1:]]
    if lines[:1] != [LANE_ROOTS_HEADER] or not all(
            len(row) == 4 and row[0].startswith("/") for row in rows):
        raise ValueError("not a lane root registry")
    return [row[0] for row in rows]


def settings_roots(path):
    """The write roots a lane settings file grants. Raises OSError or ValueError."""
    try:
        settings = json.loads(read_unlinked(path).decode("utf-8"))
        roots = settings["sandbox"]["filesystem"].get("allowWrite", [])
    except (KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("not a lane settings file")
    if not isinstance(roots, list) or not all(
            isinstance(root, str) and root.startswith("/") for root in roots):
        raise ValueError("a write root that is not absolute")
    return ["/" + root.lstrip("/") for root in roots]


def judge_folder(folder, temp_roots, sandbox_roots):
    """The reasons the review gate refuses ``folder``, one per rule; none is a yes.

    The rules are those ``StoreCheck.check_root`` in the gate's ``store.py``
    applies to the ledger's folder and to the plugin's. The caller passes the
    roots. Both the spelling given and the resolved one are judged. No file is
    made, and a lookup that fails is a reason. What lies below the folder is
    looked at last, and only when nothing else is against it.
    """
    if not os.path.isabs(folder):
        return [RELATIVE]
    try:
        # With a trailing "/" or "/." the lookup would follow a link.
        given = os.lstat(re.sub(r"(?:/\.?)+\Z", "", folder) or "/")
        found = os.stat(folder)
        real = os.path.realpath(folder)
        above = lineage(folder) + lineage(real)
        identities = {identity(each) for each in above} - {None}
    except (OSError, ValueError):
        return [NO_FOLDER]
    if not stat.S_ISDIR(found.st_mode):
        return [NO_FOLDER]
    names = [os.path.basename(each).casefold() for each in above]

    def overlaps(roots):
        """True when a root holds the folder, is it, or lies inside it."""
        for root in roots:
            root = os.path.realpath(root)
            if identity(root) in identities:
                return True
            if (found.st_dev, found.st_ino) in {identity(each) for each in lineage(root)}:
                return True
        return False

    def lane_roots():
        return [root for each in above if marked([each], LANE_ROOTS)
                for root in registry_roots(os.path.join(each, LANE_ROOTS))]

    def write_roots():
        return [root for each in above for name in os.listdir(each) if name.endswith(LANE_SETTINGS)
                for root in settings_roots(os.path.join(each, name))]

    rules = (
        (IS_LINK, lambda: stat.S_ISLNK(given.st_mode)),
        (HAND_BACK, lambda: any(name.startswith("handback") for name in names)),
        (OMP_FOLDER, lambda: ".omp" in names),
        (GIT_TREE, lambda: marked(above, ".git")),
        (GIT_FOLDER, lambda: marked(above, "HEAD", "objects")),
        (LANE_ROOT, lambda: overlaps(lane_roots())),
        (LANE_WRITABLE, lambda: overlaps(write_roots())),
        (NOT_PRIVATE, lambda: not private(found)),
        (TEMP_ROOT, lambda: overlaps(temp_roots)),
        (SANDBOX_ROOT, lambda: overlaps(sandbox_roots)),
    )
    reasons = []
    for reason, broken in rules:
        try:
            if broken():
                reasons.append(reason)
        except (OSError, ValueError):
            reasons.append(LOOKUP_FAILED)
    return reasons or judge_below(real)


def judge_below(real):
    """The first reason the review gate finds in the folders below ``real``."""
    def failed(error):
        raise error

    deadline = time.monotonic() + WALK_SECONDS
    try:
        for each, folders, files in os.walk(real, onerror=failed):
            if time.monotonic() > deadline:
                return [LOOKUP_FAILED]
            if each == real:
                continue
            name, entries = os.path.basename(each).casefold(), set(folders + files)
            if name.startswith("handback"):
                return [HAND_BACK]
            if name == ".omp":
                return [OMP_FOLDER]
            if name == ".git" or ".git" in entries:
                return [GIT_TREE]
            if {"HEAD", "objects"} <= entries:
                return [GIT_FOLDER]
    except OSError:
        return [LOOKUP_FAILED]
    return []


def listed_roots(path, absolute=True):
    """The roots one of the review gate's lists names, or None when not readable.

    One path per line; blank lines and ``#`` comments are skipped. Each path is
    absolute, or with ``absolute`` false relative to the home folder.
    """
    try:
        lines = [line.strip() for line in read_unlinked(path).decode("utf-8").splitlines()]
    except (OSError, ValueError):
        return None
    roots = [line for line in lines if line and not line.startswith("#")]
    if absolute:
        formed = all(root.startswith("/") for root in roots)
    else:
        formed = not any(part in ("", ".", "..") for root in roots for part in root.split("/"))
    return roots if roots and formed else None


def temporary_roots():
    """The listed roots, TMPDIR and Python's own temporary folder, or None."""
    roots = listed_roots(TEMP_ROOTS)
    if roots is None:
        return None
    if os.environ.get("TMPDIR"):
        roots.append(os.path.abspath(os.environ["TMPDIR"]))
    try:
        roots.append(os.path.abspath(tempfile.gettempdir()))
    except OSError:
        return None
    return roots


def sandbox_roots():
    """The listed sandbox write roots under the home folder, or None.

    As in the gate, a home folder that is relative or the filesystem root
    establishes nothing.
    """
    roots = listed_roots(SANDBOX_ROOTS, absolute=False)
    try:
        home = os.environ["HOME"] if "HOME" in os.environ else pwd.getpwuid(os.getuid()).pw_dir
        if roots is None or not os.path.isabs(home):
            return None
        home = os.path.realpath(home)
        if identity(home) == identity("/"):
            return None
    except (KeyError, OSError, ValueError):
        return None
    return [os.path.join(home, root) for root in roots]


def gate_roots():
    """(temporary roots, sandbox write roots, the gaps in reading them)."""
    temporary, sandbox, gaps = temporary_roots(), sandbox_roots(), []
    if temporary is None:
        gaps.append("the list of temporary roots could not be read")
    if sandbox is None:
        gaps.append("the folders the Claude sandbox lets a lane write could not be read")
    return temporary, sandbox, gaps


# --- check 5 --------------------------------------------------------------

def assigned_value(source, name):
    """The value node of the one plain module-level ``name = ...``, or None.

    A second binding of the name anywhere in the file, or any other form of
    it, is not recognised.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    for node in ast.walk(tree):
        # A star import does not by itself bring a name that begins with "_".
        if isinstance(node, ast.alias) and (
                (node.asname or node.name) == name or node.name == "*" and name[0] != "_"):
            return None
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return None
    bindings = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
                and node.id == name and not isinstance(node.ctx, ast.Load)]
    values = [node.value for node in tree.body if isinstance(node, ast.Assign)
              and len(node.targets) == 1 and node.targets[0] in bindings]
    return values[0] if len(bindings) == 1 and len(values) == 1 else None


def accepted_versions(source):
    """The review gate's ``SUPPORTED_VERSIONS = frozenset({"...", ...})``, or None.

    The gate's file is read, never imported, and is the only list there is.
    """
    node = assigned_value(source, "SUPPORTED_VERSIONS")
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "frozenset" and len(node.args) == 1 and not node.keywords
            and isinstance(node.args[0], ast.Set)):
        return None
    try:
        versions = ast.literal_eval(node.args[0])
    except (ValueError, TypeError):
        return None
    return versions if all(isinstance(each, str) for each in versions) else None


def package_version(source):
    """The ledger package's ``__version__ = "..."``, or None."""
    try:
        version = ast.literal_eval(assigned_value(source, "__version__"))
    except (ValueError, TypeError):
        return None
    return version if isinstance(version, str) else None


def plugin_folder(command):
    """The plugin folder ``command`` belongs to: its grandparent.

    A link to the command is followed. The spelling on PATH is kept when it
    names the same folder, so that a link in it is seen.
    """
    resolved = os.path.dirname(os.path.dirname(os.path.realpath(command)))
    given = os.path.dirname(os.path.dirname(command))
    return given if identity(given) == identity(resolved) else resolved


def judge_plugin_folder(folder, temp_roots, sandbox_roots):
    """The reasons the review gate would not load the plugin in ``folder``.

    The rules are those of ``load_ledger`` in the gate's ``ledger_runtime.py``,
    in its order: the folder holds a plugin manifest and passes every folder
    rule; the manifest names ledger-hooks and an accepted version; the package
    is the folder's own and states the same version. The package is read, not
    run. No file is made, and a lookup that fails is a reason.
    """
    manifest = os.path.join(folder, ".claude-plugin", "plugin.json")
    if not os.path.isfile(manifest):
        return [NOT_A_PLUGIN]
    reasons = ["the ledger-hooks plugin folder " + reason
               for reason in judge_folder(folder, temp_roots, sandbox_roots)]
    if os.pathsep in folder:
        # The gate finds the folder through PYTHONPATH, which splits there.
        reasons.append("the ledger-hooks plugin folder cannot be named in PYTHONPATH")
    if reasons:
        return reasons
    try:
        versions = accepted_versions(read_regular(GATE_RUNTIME))
    except (OSError, ValueError):
        versions = None
    if versions is None:
        return ["the versions the review gate accepts could not be read"]
    try:
        metadata = json_object(read_regular(manifest))
    except (OSError, ValueError):
        metadata = {}
    if metadata.get("name") != "ledger-hooks":
        return [NOT_A_PLUGIN]
    version = metadata.get("version")
    if not isinstance(version, str) or version not in versions:
        return [UNACCEPTED]
    package = os.path.join(os.path.realpath(folder), "ledger")
    if os.path.realpath(package) != package:
        return ["the ledger package is not inside its plugin"]
    try:
        stated = package_version(read_regular(os.path.join(package, "__init__.py")))
    except (OSError, ValueError):
        return ["the ledger package of the plugin could not be read"]
    return [] if stated == version else [UNACCEPTED]


def check_ledger():
    command = find_tool("ledger")
    if command is None:
        gaps = ["ledger is not on PATH"]
    else:
        temporary, sandbox, gaps = gate_roots()
        if not gaps:
            gaps = judge_plugin_folder(plugin_folder(command), temporary, sandbox)
    return verdict("ledger", "ledger on PATH is from a ledger-hooks plugin with a version the "
                   "review gate accepts, in a folder it would load it from " + PACKAGE_LIMIT, gaps)


# --- check 6 --------------------------------------------------------------

def in_temp_root(path, roots):
    """True when ``path`` is one of ``roots`` or lies under one. Raises OSError.

    Compared as text, and by file identity, which also catches another
    spelling of the same folder (letter case, for one).
    """
    above = lineage(path)
    identities = {identity(each) for each in above} - {None}
    for root in roots:
        if identity(root) in identities:
            return True
        for spelling in (root, os.path.realpath(root)):
            if (spelling.rstrip("/") or "/") in above:
                return True
    return False


def judge_database_path(path, temp_roots):
    """The reasons ``path`` cannot hold the ledger, one per rule; none is a yes.

    Judges the string: both the spelling given and the resolved one. It makes
    and opens no file, and says nothing about whether one is there. A lookup
    that fails is a reason too.
    """
    if not os.path.isabs(path):
        return [NOT_ABSOLUTE]
    reasons = []
    try:
        spellings = (path, os.path.realpath(path))
    except (OSError, ValueError):
        return [TEMP_ROOT_UNKNOWN, GIT_TREE_UNKNOWN]
    try:
        if any(in_temp_root(each, temp_roots) for each in spellings):
            reasons.append(IN_TEMP_ROOT)
    except (OSError, ValueError):
        reasons.append(TEMP_ROOT_UNKNOWN)
    try:
        if any(marked(lineage(os.path.dirname(each)), ".git") for each in spellings):
            reasons.append(IN_GIT_TREE)
    except (OSError, ValueError):
        reasons.append(GIT_TREE_UNKNOWN)
    return reasons


def is_database(path):
    """True for a regular file that begins with the SQLite header.

    Read as bytes: opening it as a database could write beside it.
    """
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return False
        with open(path, "rb") as handle:
            return handle.read(len(SQLITE_HEADER)) == SQLITE_HEADER
    except (OSError, ValueError):
        return False


def judge_file(path):
    """The reasons the review gate refuses a file; none when nothing is there."""
    try:
        status = os.lstat(path)
    except OSError as error:
        return [] if error.errno in ABSENT else [LOOKUP_FAILED]
    if stat.S_ISLNK(status.st_mode):
        return [IS_LINK]
    if not stat.S_ISREG(status.st_mode):
        return [NOT_REGULAR]
    reasons = [] if status.st_nlink == 1 else [SECOND_NAME]
    return reasons if private(status) else reasons + [NOT_PRIVATE]


def family_config_accepted(path):
    """True when the ledger's ``config.json`` is absent or one the gate reads."""
    try:
        os.lstat(path)
    except OSError as error:
        return error.errno == errno.ENOENT
    try:
        value = json.loads(read_unlinked(path).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(value, dict) and (
        "review_second_family" not in value or value["review_second_family"] in SECOND_FAMILIES)


def judge_database_files(path):
    """The reasons the review gate refuses the database file or one beside it."""
    reasons = ["LEDGER_DB " + reason for reason in judge_file(path)]
    for suffix in ("-wal", "-shm"):
        reasons += ["the %s file of LEDGER_DB %s" % (suffix, reason)
                    for reason in judge_file(path + suffix)]
    if not family_config_accepted(os.path.join(os.path.dirname(path), "config.json")):
        reasons.append("the config.json beside LEDGER_DB is not one the review gate accepts")
    return reasons


def check_database():
    path = os.environ.get("LEDGER_DB")
    if not path:
        gaps = ["LEDGER_DB is not set"]
    else:
        temporary, sandbox, gaps = gate_roots()
        if not gaps:
            gaps = judge_database_path(path, temporary)
        # A relative path names a different file from every folder.
        if os.path.isabs(path) and not is_database(path):
            gaps.append("LEDGER_DB does not name an existing SQLite database")
        if not gaps:
            gaps = ["the folder of LEDGER_DB " + reason for reason in
                    judge_folder(os.path.dirname(path), temporary, sandbox)]
            gaps += judge_database_files(path)
    return verdict("ledger-db", "LEDGER_DB names an existing database outside git trees and "
                   "temporary roots, in a folder the review gate accepts " + HEADER_LIMIT, gaps)


# --- checks 7 to 9 --------------------------------------------------------

def check_hook():
    done = output_of_own(HOOK_PREREQ, "--harness", "claude", "--project-dir", CHECKOUT)
    gaps = [] if done is not None else ["the hook prerequisite for a Claude driver is not met"]
    return verdict("hook", "skills/orchestrate/managed_hook_prereq.py exited 0 for a Claude driver "
                   "in this checkout " + HOOK_LIMIT, gaps)


def check_config():
    return Result(NOT_CHECKED, None, "launcher config files")


def check_cmux():
    if find_tool("cmux") is None:
        return Result(NOTE, "cmux", "cmux is not on PATH; only seats need it")
    return Result(PASS, "cmux", "cmux is on PATH")


# --- check 10 -------------------------------------------------------------

def judge_loop_folder(home):
    """Why ``~/claude-toolkit`` is not a link to this checkout, or None when it is.

    A real folder is refused even when it is this checkout. The two ends are
    compared by identity, so any spelling of the checkout counts.
    """
    if not os.path.isabs(home):
        return "and HOME is not set to an absolute path"
    path = os.path.join(home, LOOP_FOLDER)
    try:
        if not marked([home], LOOP_FOLDER):
            return "and nothing is there"
        if not stat.S_ISLNK(os.lstat(path).st_mode):
            return "which is not a symbolic link"
        found = identity(path)
        if found is None:
            return "which is a symbolic link to nothing"
        if found != identity(CHECKOUT):
            return "which is a symbolic link to something other than this checkout"
    except (OSError, ValueError):
        return "which could not be looked at, or is a loop of links"
    return None


def check_loop_folder():
    reason = judge_loop_folder(os.environ.get("HOME", ""))
    return verdict("loop-folder", LOOP_TEXT + "which is a symbolic link to this checkout",
                   [] if reason is None else [LOOP_TEXT + reason])


# --- checks 11 and 12 -----------------------------------------------------

def check_second_family():
    """Ask the launchers' own admission check. It reads files and git objects only."""
    done = output_of_own(LANE_ENGINE, "check")
    verified = done is not None and ADAPTER_VERIFIED.fullmatch(done) is not None
    return verdict("second-family", "scripts/lane_engine.py check exited 0 and printed one "
                   "lane_engine=ok line " + ADAPTER_LIMIT,
                   [] if verified else ["scripts/lane_engine.py check does not report a declared "
                                        "second-family adapter that verifies"])


def judge_harness_paths(paths):
    """Why the paths the close resolves do not serve it, or None when they do.

    ``paths`` is what harness_paths.py prints, by key. That script refuses
    without a root or ``close-paths-meter.json``, or when a trust standard it
    is told to find is not there. It leaves out a key that is set to null, and
    only joins the other names, so what is there is looked at here. The memory
    index is no file of the root, and a new account has none yet. The report
    folder is no part of the root either, and the close makes it. An optional
    file may be absent, but one that cannot be looked at is still a reason.
    """
    if "harness_root" not in paths:
        return ("skills/session-handoff/harness_paths.py gives no paths: it needs HARNESS_ROOT or "
                "harness_root.root, both trust standards and a valid close-paths-meter.json")
    if not all(key in paths for key in TRUST_PATHS):
        return ("skills/session-handoff/harness_paths.py leaves out a trust standard: "
                "trust_ladder_standard and trust_grants_standard must both be set")
    wanted = {key: path for key, path in paths.items()
              if key not in ("memory_index", "report_dir")}
    if not all(isinstance(path, str) and os.path.isabs(path) for path in wanted.values()):
        return "skills/session-handoff/harness_paths.py gives a path that is not absolute"
    try:
        absent = [key for key, path in wanted.items() if identity(path) is None]
        if any(key not in OPTIONAL_PATHS for key in absent):
            return ("a file or folder that skills/session-handoff/harness_paths.py resolves is not "
                    "there; run it to see them")
        if not stat.S_ISDIR(os.stat(paths["harness_root"]).st_mode):
            return "the harness root is not a folder"
    except (OSError, ValueError):
        return ("a file or folder that skills/session-handoff/harness_paths.py resolves could not "
                "be looked at")
    return None


def absent_optional(paths):
    """The names of the optional files that have no path or are not there."""
    return [name for key, name in OPTIONAL_PATHS.items()
            if key not in paths or identity(paths[key]) is None]


def check_harness_root():
    # Without --write and --init-root the script makes nothing.
    paths = json_object(output_of_own(HARNESS_PATHS, "--json"))
    reason = judge_harness_paths(paths)
    found = ("skills/session-handoff/harness_paths.py resolves its paths with the environment "
             "given here, and what they name is there")
    absent = [] if reason is not None else absent_optional(paths)
    if absent:
        return Result(NOTE, "harness-root", found + ", except for optional files that are not there "
                      "or not set: " + ", ".join(absent) + " " + ROOT_LIMIT)
    return verdict("harness-root", found + " " + ROOT_LIMIT, [] if reason is None else [reason])


# --- the command ----------------------------------------------------------

def parse(arguments):
    """The two option values by name, or None for a command line not accepted."""
    grammar = {"--github-account": ACCOUNT, "--target-repo": REPOSITORY}
    options = {}
    for index in range(0, len(arguments), 2):
        pair = arguments[index:index + 2]
        if len(pair) != 2 or pair[0] not in grammar or pair[0] in options:
            return None
        if grammar[pair[0]].fullmatch(pair[1]) is None:
            return None
        options[pair[0]] = pair[1]
    return options


def line_of(result):
    if result.status == NOT_CHECKED:
        return "%s: %s" % (result.status, result.text)
    line = "%s %s: %s" % result
    # Added here so that no line of this check is without it, whatever its cause.
    return line + "; " + DOCUMENTS_LIMIT if result.check == "ledger-db" else line


def exit_code(results):
    """1 when any result is a GAP, else 0."""
    return 1 if any(result.status == GAP for result in results) else 0


def main(arguments):
    if arguments == ["--help"]:
        print(__doc__.strip())
        return 0
    options = parse(arguments)
    if options is None:
        print(USAGE, file=sys.stderr)
        return 2
    checks = (
        ("tools", check_tools),
        ("pyyaml", check_yaml),
        ("github", lambda: check_github(options.get("--github-account"),
                                        options.get("--target-repo"))),
        ("logins", check_logins),
        ("ledger", check_ledger),
        ("ledger-db", check_database),
        ("hook", check_hook),
        ("config", check_config),
        ("cmux", check_cmux),
        ("loop-folder", check_loop_folder),
        ("second-family", check_second_family),
        ("harness-root", check_harness_root),
    )
    results = []
    for name, check in checks:
        try:
            result = check()
        except Exception:  # whatever went wrong, nothing was established
            result = Result(GAP, name, "the check could not be completed")
        results.append(result)
        print(line_of(result), flush=True)
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
