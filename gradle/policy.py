"""Safety policy for unattended (agent-initiated) Gradle task runs.

Sources: built-in defaults, the user file (``~/.config/lazygradle/policy.json``,
honouring ``XDG_CONFIG_HOME`` and the ``LAZYGRADLE_POLICY`` override) and the
project file (``<project_dir>/.lazygradle.json`` key ``"policy"``).

Precedence for each task name: deny (any source) > user allow > built-in/user
confirm > project allow > project confirm > default allow. A project file (which
arrives with a cloned repository) can therefore tighten the policy but cannot
switch off the user's or the built-in confirm rules.

Every task Gradle would run is checked: the ``task`` argument and every bare word
in the arguments (Gradle runs those as tasks too). Gradle also accepts abbreviated
names (``pTML`` for ``publishToMavenLocal``); ``Policy.check_project`` expands them
against the project's task list before matching, and the overall decision is the
strictest one over all names.
"""

import json
import os
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ACTIONS = ("deny", "confirm", "allow")
PROJECT_FILE = ".lazygradle.json"

# Built-in confirm globs. "*Release" is handled separately so that Android
# build variants such as assembleRelease or bundleRelease stay unattended.
DEFAULT_CONFIRM = [
    "publish*",
    "*publish*",
    "upload*",
    "deploy*",
    "release*",
    "*release",
    "uninstall*",
    "wrapper",
]

# Task-name prefixes (lowercase) that build, check or install a release
# variant without publishing it. They exempt the built-in "*release" glob.
RELEASE_BUILD_PREFIXES = (
    "assemble", "bundle", "compile", "package", "lint", "lintvital",
    "test", "unittest", "build", "check", "create", "dex", "minify",
    "shrink", "optimize", "process", "generate", "merge", "validate",
    "verify", "extract", "install", "javadoc", "kapt", "ksp", "transform",
)

SECRET_WORDS = ("password", "token", "secret")

# Options (short, long) whose use changes what the invocation targets.
_SHORT_BLOCKED = {"-I": "init script", "-p": "project dir", "-g": "gradle user home",
                  "-c": "settings file", "-b": "build file"}
_LONG_BLOCKED = {"--init-script": "init script", "--project-dir": "project dir",
                 "--gradle-user-home": "gradle user home",
                 "--settings-file": "settings file", "--build-file": "build file"}
_BLOCKED_PROPS = ("-Dgradle.user.home", "-Dorg.gradle.user.home")

# Options whose value may follow as a separate argument; that value is not a task.
_VALUE_OPTIONS = {
    "-x", "--exclude-task", "-P", "--project-prop", "-D", "--system-prop", "-I", "--init-script",
    "-p", "--project-dir", "-g", "--gradle-user-home", "-c", "--settings-file", "-b", "--build-file",
    "--include-build", "--console", "--warning-mode", "--max-workers", "--priority",
    "--project-cache-dir", "-F", "--dependency-verification", "-M", "--write-verification-metadata",
    "--update-locks", "--configuration-cache-problems", "--tests", "--task", "--configuration",
    "--dependency", "--type", "--dsl", "--package", "--project-name", "--test-framework",
    "--gradle-version", "--distribution-type", "--gradle-distribution-url",
    "--gradle-distribution-sha256-sum", "--validate-url",
}


@dataclass
class Decision:
    action: str  # "allow" | "confirm" | "deny"
    reason: str
    matched: Optional[str] = None


@dataclass
class Policy:
    deny: List[str] = field(default_factory=list)
    confirm: List[str] = field(default_factory=lambda: list(DEFAULT_CONFIRM))
    allow: List[str] = field(default_factory=list)
    project_dir: Optional[str] = None
    warning: Optional[str] = None
    # Set when a policy file exists but cannot be used. Its rules are unknown, so every
    # run is refused until the file is fixed rather than run without them.
    error: Optional[str] = None

    project_allow: List[str] = field(default_factory=list)
    project_confirm: List[str] = field(default_factory=list)

    def check(self, task: str, args: Optional[List[str]] = None,
              known_tasks: Optional[Iterable[str]] = None) -> Decision:
        """Decide for ``task`` plus the bare task words in ``args``.

        ``known_tasks`` (task names or paths, e.g. from ``gradlew tasks --all``) enables
        expansion of abbreviated names; without it names are matched literally.
        """
        args = list(args or [])
        if self.error:
            return Decision("deny", f"the policy cannot be read ({self.error}); fix or remove the file", None)
        bad = _bad_text(task)
        if bad:
            return Decision("deny", f"task name {bad}", None)
        if task.startswith("-"):
            return Decision("deny", "task name looks like an option", task)
        reason = validate_args(args, self.project_dir)
        if reason:
            return Decision("deny", reason, None)

        known = _bare_names(known_tasks) if known_tasks is not None else None
        decisions = [self._check_word(word, known, from_args=i > 0)
                     for i, word in enumerate(task_words(task, args))]
        for wanted in ("deny", "confirm"):
            for decision in decisions:
                if decision.action == wanted:
                    return decision
        if decisions[0].matched is None or decisions[0].reason.endswith("allowed by the project"):
            arg = _secret_arg(args)
            if arg:
                return Decision("confirm", f"argument '{arg.split('=')[0]}' looks like a credential",
                                "-P*secret")
        return decisions[0]

    def check_project(self, task: str, args: Optional[List[str]] = None, refresh: bool = True) -> Decision:
        """``check`` with abbreviations expanded against ``project_dir``'s task list.

        A literal deny is returned without consulting Gradle; otherwise the cached task
        list is used (refreshed once when missing or when a name matches nothing in it).
        When the task list cannot be had, a name no rule mentions might still be an
        abbreviation of a guarded task, so it needs confirmation.

        ``refresh=False`` never runs Gradle and never touches the config: it uses the
        cached task list if there is one and otherwise matches names literally, saying so
        in the reason. Use it to preview a decision (``--dry-run``).
        """
        first = self.check(task, args)
        if first.action == "deny" or not self.project_dir:
            return first
        words = task_words(task, list(args or []))
        known = known_task_names(self.project_dir, words, refresh=refresh)
        if known is not None:
            return self.check(task, args, known_tasks=known)
        if first.action != "allow":
            return first
        if not refresh:
            return Decision("allow", first.reason + " (task list not cached, so abbreviated names were not expanded)",
                            first.matched)
        unmatched = [w for i, w in enumerate(words) if self._check_word(w, None, from_args=i > 0).matched is None]
        if unmatched:
            return Decision(
                "confirm",
                f"Gradle could not list this project's tasks, so '{unmatched[0]}' cannot be checked "
                "for being an abbreviation of a guarded task",
                None,
            )
        return first

    def _check_word(self, word: str, known: Optional[set], from_args: bool) -> Decision:
        names, resolved = _expand(word, known)
        label = f"task '{word}'" + (" (from the arguments)" if from_args else "")
        if resolved:
            label += f" (resolves to {', '.join(repr(r) for r in resolved)})"
        hit = self._match(self.deny, names)
        if hit:
            return Decision("deny", f"{label} denied by policy", hit)
        hit = self._match(self.allow, names)
        if hit:
            return Decision("allow", f"{label} explicitly allowed", hit)
        hit = self._match(self.confirm, names, builtin_release_guard=True)
        if hit:
            return Decision("confirm", f"{label} requires confirmation", hit)
        hit = self._match(self.project_allow, names)
        if hit:
            return Decision("allow", f"{label} allowed by the project", hit)
        hit = self._match(self.project_confirm, names)
        if hit:
            return Decision("confirm", f"{label} requires confirmation", hit)
        return Decision("allow", "no policy rule matched", None)

    @staticmethod
    def _match(patterns: List[str], names: List[str], builtin_release_guard: bool = False) -> Optional[str]:
        for pattern in patterns:
            p = pattern.lower()
            for name in names:
                if not fnmatchcase(name, p):
                    continue
                if builtin_release_guard and pattern in DEFAULT_CONFIRM and _is_release_build(name, p):
                    continue
                return pattern
        return None


def task_words(task: str, args: List[str]) -> List[str]:
    """``task`` followed by every argument Gradle would treat as a task name."""
    words = [task]
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if not isinstance(arg, str) or not arg:
            continue
        if arg.startswith("-"):
            skip_next = arg in _VALUE_OPTIONS
            continue
        words.append(arg)
    return words


def _bare_names(tasks: Iterable[str]) -> set:
    return {str(t).rsplit(":", 1)[-1] for t in tasks if t}


def _abbreviation_patterns(name: str) -> List["re.Pattern[str]"]:
    """Case-insensitive prefix patterns matching what Gradle's NameMatcher would select."""
    boundary = re.compile(r"((^|[^\w\s])[a-z]+)|(([^\w\s]|[A-Z])[a-z]*)")
    parts, pos = [], 0
    for m in boundary.finditer(name):
        if m.start() > pos:
            parts.append(re.escape(name[pos:m.start()]))
        parts.append(re.escape(m.group()) + "[a-z0-9]*")
        pos = m.end()
    parts.append(re.escape(name[pos:]))
    patterns = [re.compile("".join(parts), re.IGNORECASE)]
    if "-" in name:
        kebab = "-".join(re.escape(seg) + "[a-z0-9]*" for seg in name.split("-"))
        patterns.append(re.compile(kebab, re.IGNORECASE))
    return patterns


def _expand(word: str, known: Optional[set]) -> Tuple[List[str], List[str]]:
    """Names to match for ``word`` and the known tasks it abbreviates (if not exact)."""
    names = _candidates(word)
    bare = word.strip().rsplit(":", 1)[-1]
    if known is None or not bare or bare in known:
        return names, []
    patterns = _abbreviation_patterns(bare)
    resolved = sorted(k for k in known if any(p.match(k) for p in patterns))
    prefix = word.strip()[: len(word.strip()) - len(bare)]
    for name in resolved:
        names.extend(n for n in _candidates(prefix + name) if n not in names)
    return names, resolved


def known_task_names(project_dir: str, words: Optional[List[str]] = None,
                     refresh: bool = True) -> Optional[List[str]]:
    """Task names of ``project_dir`` from LazyGradle's cache, listing them with Gradle when needed.

    The cache is refreshed when it is empty or when one of ``words`` matches no cached
    task (a stale cache could hide a newly added task an abbreviation now selects).
    Refreshing registers the project in the config as a side effect. With
    ``refresh=False`` only the cache is read. Returns None when no task list is available.
    """
    from gradle.gradle_manager import GradleManager
    from gradle.paths import project_key

    try:
        manager = GradleManager(shared=True)
    except (OSError, ValueError):
        return None
    project_dir = project_key(project_dir)
    info = manager.get_project_info(project_dir)
    names = [t.name for t in info.tasks] if info is not None else []
    if not refresh:
        return names or None
    if names and not _has_unknown(words or [], _bare_names(names)):
        return names
    manager.add_project(project_dir)
    if manager.update_project_tasks(project_dir):
        return names or None
    info = manager.get_project_info(project_dir)
    return [t.name for t in info.tasks] if info is not None else None


def _has_unknown(words: List[str], known: set) -> bool:
    for word in words:
        bare = word.strip().rsplit(":", 1)[-1]
        if bare in known:
            continue
        if not any(p.match(k) for p in _abbreviation_patterns(bare) for k in known):
            return True
    return False


def _bad_text(value: str) -> Optional[str]:
    if "\x00" in value:
        return "contains a NUL character"
    if "\n" in value or "\r" in value:
        return "contains a newline"
    return None


def _candidates(task: str) -> List[str]:
    """Lowercased forms to match: full path (':app:publish') and bare name ('publish')."""
    full = task.strip().lower()
    bare = full.rsplit(":", 1)[-1]
    return [full, bare] if bare != full else [full]


def _is_release_build(name: str, pattern: str) -> bool:
    """True when only the generic '*release' glob matched an Android build task."""
    if pattern != "*release":
        return False
    bare = name.rsplit(":", 1)[-1]
    return bare.startswith(RELEASE_BUILD_PREFIXES) and not bare.startswith("release")


def _secret_arg(args: List[str]) -> Optional[str]:
    for arg in args:
        if arg.startswith("-P") and any(w in arg.lower() for w in SECRET_WORDS):
            return arg
    return None


def validate_args(args: List[str], project_dir: Optional[str] = None) -> Optional[str]:
    """Return a reason string if args would escape the intended invocation, else None."""
    base = Path(project_dir or ".").resolve()
    for i, arg in enumerate(args):
        if not isinstance(arg, str):
            return "arguments must be strings"
        bad = _bad_text(arg)
        if bad:
            return f"argument {bad}"
        for short, what in _SHORT_BLOCKED.items():
            if arg.startswith(short):
                return f"option '{short}' ({what}) is not allowed"
        name = arg.split("=", 1)[0]
        if name in _LONG_BLOCKED:
            return f"option '{name}' ({_LONG_BLOCKED[name]}) is not allowed"
        if arg.startswith(_BLOCKED_PROPS):
            return f"property '{name}' (gradle user home) is not allowed"
        if name == "--include-build":
            value = arg.split("=", 1)[1] if "=" in arg else (args[i + 1] if i + 1 < len(args) else "")
            if not value:
                return "option '--include-build' needs a value"
            if not _inside(base, value):
                return f"'--include-build {value}' points outside the project"
    return None


def _inside(base: Path, value: str) -> bool:
    target = Path(value).expanduser()
    target = target if target.is_absolute() else base / target
    try:
        target.resolve().relative_to(base)
    except ValueError:
        return False
    return True


def user_policy_path() -> Path:
    override = os.environ.get("LAZYGRADLE_POLICY")
    if override:
        return Path(override).expanduser()
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "lazygradle" / "policy.json"


def _read_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    if not path.is_file():
        return None, None
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, ValueError) as e:
        return None, f"{path}: cannot read policy ({e})"


def _parse_rules(data: Any, source: str) -> Tuple[Dict[str, List[str]], List[str], List[str]]:
    """Rules, warnings (ignorable) and errors (rules that were written but cannot be used)."""
    rules: Dict[str, List[str]] = {a: [] for a in ACTIONS}
    warnings: List[str] = []
    errors: List[str] = []
    if not isinstance(data, dict):
        return rules, warnings, [f"{source}: policy must be a JSON object"]
    for key, value in data.items():
        if key not in ACTIONS:
            warnings.append(f"{source}: unknown policy key '{key}' ignored")
        elif not isinstance(value, list) or not all(isinstance(p, str) for p in value):
            errors.append(f"{source}: '{key}' must be a list of strings")
        else:
            rules[key] = value
    return rules, warnings, errors


def load_policy(project_dir: Optional[str] = None) -> Policy:
    """Build a Policy from defaults, the user file and the project file."""
    policy = Policy(project_dir=str(project_dir) if project_dir else None)
    warnings: List[str] = []
    errors: List[str] = []  # a file whose rules could not be loaded at all

    sources: List[Tuple[Path, bool]] = [(user_policy_path(), False)]
    if project_dir:
        sources.append((Path(project_dir) / PROJECT_FILE, True))
    for path, nested in sources:
        data, err = _read_json(path)
        if err:
            errors.append(err)
            continue
        if data is None:
            continue
        if nested:
            if not isinstance(data, dict):
                errors.append(f"{path}: must be a JSON object")
                continue
            data = data.get("policy")
            if data is None:
                continue
        rules, warns, broken = _parse_rules(data, str(path))
        warnings.extend(warns)
        errors.extend(broken)
        policy.deny.extend(rules["deny"])
        if nested:  # project file: may not override user or built-in confirm rules
            policy.project_allow.extend(rules["allow"])
            policy.project_confirm.extend(rules["confirm"])
        else:
            policy.allow.extend(rules["allow"])
            policy.confirm.extend(rules["confirm"])

    policy.error = "; ".join(errors) or None
    policy.warning = "; ".join(errors + warnings) or None
    return policy
