"""Static, fast project introspection. No Gradle invocation unless refresh=True."""
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SETTINGS_FILES = ("settings.gradle.kts", "settings.gradle")
BUILD_FILES = ("build.gradle.kts", "build.gradle")
LANGUAGE_DIRS = ("java", "kotlin", "groovy", "scala", "resources")

_STRING_OR_COMMENT = re.compile(
    r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|//[^\n]*|/\*.*?\*/""", re.DOTALL
)
_QUOTED = r"""(?:"[^"\n]*"|'[^'\n]*')"""
_INCLUDE = re.compile(
    r"\binclude\s*\(?\s*((?:" + _QUOTED + r"\s*,?\s*)+)"
)
_PROJECT_DIR = re.compile(
    r"""\bproject\(\s*["']([^"']+)["']\s*\)\.projectDir\s*=\s*([^\n]+)"""
)
_FILE_ARG = re.compile(
    r"""(?:\bnew\s+)?\b(?:file|File)\(\s*(?:(?:settingsDir|rootDir|settings\.rootDir)\s*,\s*)?["']([^"']+)["']\s*\)"""
)
_ROOT_NAME = re.compile(r"""\brootProject\.name\s*=\s*["']([^"']+)["']""")
_DIST_VERSION = re.compile(r"gradle-([0-9][^/\\]*?)-(?:bin|all)\.zip")


def strip_comments(text: str) -> str:
    """Remove // and /* */ comments while leaving string literals intact."""
    return _STRING_OR_COMMENT.sub(lambda m: m.group(1) or "", text)


def read_text(path: Path, warnings: List[str]) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        warnings.append(f"Could not read {path}: {e}")
        return None


def find_file(directory: Path, names: Tuple[str, ...]) -> Optional[Path]:
    for name in names:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def _normalize_module(name: str) -> str:
    return ":" + name.strip(":").replace("/", ":")


def parse_settings(project_dir: str) -> Tuple[str, Dict[str, Path], Optional[Path], List[str]]:
    """Return (root name, {module path: directory}, settings file, warnings).

    The root module ':' is always present. Implicit parent modules are included.
    """
    root = Path(project_dir).resolve()
    warnings: List[str] = []
    modules: Dict[str, Path] = {":": root}
    root_name = root.name
    settings = find_file(root, SETTINGS_FILES)
    if settings is None:
        return root_name, modules, None, warnings
    text = read_text(settings, warnings)
    if text is None:
        return root_name, modules, settings, warnings
    text = strip_comments(text)
    m = _ROOT_NAME.search(text)
    if m:
        root_name = m.group(1)
    for inc in _INCLUDE.finditer(text):
        for raw in re.findall(_QUOTED, inc.group(1)):
            path = _normalize_module(raw[1:-1])
            parts = path.strip(":").split(":")
            for i in range(1, len(parts) + 1):
                sub = ":" + ":".join(parts[:i])
                modules.setdefault(sub, root.joinpath(*parts[:i]))
    for m in _PROJECT_DIR.finditer(text):
        path = _normalize_module(m.group(1))
        arg = _FILE_ARG.search(m.group(2))
        if path not in modules:
            warnings.append(f"projectDir override for unknown module {path} ignored")
        elif arg is None:
            warnings.append(f"Non-trivial projectDir override for {path} ignored")
        else:
            modules[path] = (root / arg.group(1)).resolve()
    return root_name, modules, settings, warnings


def _plugins_block(text: str) -> str:
    m = re.search(r"(?m)^\s*plugins\s*\{", text)
    if not m:
        return ""
    depth, i = 1, m.end()
    while i < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return text[m.end():i - 1]


def detect_plugins(text: str) -> List[str]:
    """Statically detect plugin ids from a plugins { } block and apply statements."""
    text = strip_comments(text)
    found: List[str] = []
    for line in _plugins_block(text).splitlines():
        line = line.strip().rstrip(";")
        if (m := re.match(r"""id\s*\(?\s*["']([^"']+)["']""", line)):
            found.append(m.group(1))
        elif (m := re.match(r"""kotlin\s*\(\s*["']([^"']+)["']""", line)):
            found.append("org.jetbrains.kotlin." + m.group(1))
        elif (m := re.match(r"alias\s*\(\s*([^)]+?)\s*\)", line)):
            found.append("alias:" + m.group(1))
        elif (m := re.match(r"`([\w.\-]+)`", line)) or (m := re.match(r"([A-Za-z][\w\-]*)\s*$", line)):
            found.append(m.group(1))
    for m in re.finditer(r"""\bapply\s*\(?\s*plugin\s*[:=]\s*["']([^"']+)["']""", text):
        found.append(m.group(1))
    return list(dict.fromkeys(found))


def is_android(plugins: List[str]) -> bool:
    return any(p.startswith("com.android.") or p.startswith("android") for p in plugins)


def detect_java(text: str) -> Dict[str, Optional[str]]:
    text = strip_comments(text)
    info: Dict[str, Optional[str]] = {
        "toolchain": None, "source_compatibility": None, "target_compatibility": None,
    }
    if (m := re.search(r"JavaLanguageVersion\.of\(\s*[\"']?(\d+)", text)) or \
            (m := re.search(r"\bjvmToolchain\(\s*(\d+)", text)):
        info["toolchain"] = m.group(1)
    for key, prop in (("source_compatibility", "sourceCompatibility"),
                      ("target_compatibility", "targetCompatibility")):
        m = re.search(prop + r"""\s*=?\s*(?:JavaVersion\.VERSION_)?["']?([0-9][0-9_.]*)""", text)
        if m:
            info[key] = m.group(1).replace("_", ".")
    return info


def source_sets_on_disk(module_dir: Path) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {}
    src = module_dir / "src"
    if not src.is_dir():
        return result
    for ss in sorted(p for p in src.iterdir() if p.is_dir()):
        langs = [lang for lang in LANGUAGE_DIRS if (ss / lang).is_dir()]
        if langs:
            result[ss.name] = langs
    return result


def _wrapper_info(root: Path, warnings: List[str]) -> Dict[str, object]:
    props = root / "gradle" / "wrapper" / "gradle-wrapper.properties"
    info: Dict[str, object] = {"properties_file": None, "distribution_url": None, "version": None}
    if not props.is_file():
        return info
    info["properties_file"] = str(props)
    text = read_text(props, warnings) or ""
    m = re.search(r"(?m)^\s*distributionUrl\s*=\s*(.+?)\s*$", text)
    if m:
        url = m.group(1).replace("\\:", ":")
        info["distribution_url"] = url
        v = _DIST_VERSION.search(url)
        info["version"] = v.group(1) if v else None
        if not v:
            warnings.append("Could not parse Gradle version from distributionUrl")
    return info


def _describe_module(path: str, directory: Path, root: Path, warnings: List[str]) -> Dict[str, object]:
    build = find_file(directory, BUILD_FILES)
    plugins: List[str] = []
    java: Dict[str, Optional[str]] = {}
    if build is not None:
        text = read_text(build, warnings)
        if text is not None:
            try:
                plugins = detect_plugins(text)
                java = detect_java(text)
            except Exception as e:  # never raise on odd build files
                warnings.append(f"Could not parse {build}: {e}")
    try:
        rel = os.path.relpath(directory, root)
    except ValueError:
        rel = str(directory)
    return {
        "path": path,
        "dir": str(directory),
        "rel_dir": "" if rel == "." else rel,
        "exists": directory.is_dir(),
        "build_file": str(build) if build else None,
        "plugins": plugins,
        "java": java,
        "source_sets": source_sets_on_disk(directory),
    }


def _cached_tasks(manager, project_dir: str, refresh: bool, warnings: List[str]) -> Optional[List[str]]:
    if manager is None:
        return None
    try:
        if refresh:
            manager.add_project(project_dir)
            err = manager.update_project_tasks(project_dir)
            if err:
                warnings.append(err)
        info = manager.get_project_info(project_dir)
        if info is None or not info.tasks:
            return None
        return [t.name for t in info.tasks]
    except Exception as e:
        warnings.append(f"Could not read cached tasks: {e}")
        return None


def describe_project(project_dir: str, manager=None, refresh: bool = False) -> dict:
    """Describe a Gradle project statically. Never raises on unparseable files."""
    root = Path(project_dir).resolve()
    warnings: List[str] = []
    if not root.is_dir():
        return {"project_dir": str(root), "root_project": root.name, "modules": [],
                "warnings": [f"Not a directory: {root}"]}
    try:
        root_name, modules, settings, parse_warnings = parse_settings(str(root))
    except Exception as e:
        root_name, modules, settings, parse_warnings = root.name, {":": root}, None, [
            f"Could not parse settings: {e}"]
    warnings.extend(parse_warnings)
    gradlew = root / "gradlew"
    root_build = find_file(root, BUILD_FILES)
    dsl_file = settings or root_build
    return {
        "project_dir": str(root),
        "root_project": root_name,
        "build_dsl": None if dsl_file is None else ("kotlin" if dsl_file.suffix == ".kts" else "groovy"),
        "settings_file": str(settings) if settings else None,
        "wrapper": _wrapper_info(root, warnings),
        "gradlew": {
            "path": str(gradlew),
            "exists": gradlew.is_file(),
            "executable": gradlew.is_file() and os.access(gradlew, os.X_OK),
        },
        "modules": [_describe_module(p, d, root, warnings) for p, d in modules.items()],
        "cached_tasks": _cached_tasks(manager, str(root), refresh, warnings),
        "warnings": warnings,
    }
