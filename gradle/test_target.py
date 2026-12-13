"""Resolve a test file (+ optional method/line) to a Gradle module, task and --tests args."""
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from gradle.introspect import (
    BUILD_FILES, LANGUAGE_DIRS, detect_plugins, find_file, is_android, parse_settings, read_text,
)

TEST_EXTENSIONS = (".java", ".kt", ".groovy", ".scala")
_TEST_ANNOTATION = re.compile(
    r"@(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate|org\.junit\.[\w.]*Test)\b")
_METHOD_DECL = re.compile(
    r"""(?:\bfun\s+(?:<[^>]*>\s*)?(?:`([^`]+)`|(\w+))\s*\("""
    r"""|\b(?:void|def)\s+(?:"([^"]+)"|'([^']+)'|(\w+))\s*\()""")
_PACKAGE = re.compile(r"(?m)^\s*package\s+([\w.`]+)")


class TestTargetError(ValueError):
    """The file is not a resolvable test source."""

    __test__ = False  # not a pytest class


def _find_module(root: Path, file: Path, modules: Dict[str, Path]) -> Tuple[str, Path]:
    by_dir = {d.resolve(): p for p, d in modules.items()}
    for directory in file.parents:
        if directory in by_dir:
            return by_dir[directory], directory
        if find_file(directory, BUILD_FILES) is not None:
            rel = directory.relative_to(root).parts
            return ":" + ":".join(rel), directory
        if directory == root:
            break
    return ":", root


def _android_task(source_set: str) -> Optional[str]:
    if source_set == "test":
        return "testDebugUnitTest"
    if source_set == "androidTest":
        return "connectedDebugAndroidTest"
    m = re.fullmatch(r"test([A-Z]\w*)", source_set)  # e.g. testRelease
    return f"test{m.group(1)}UnitTest" if m else None


def _task_name(source_set: str, android: bool) -> str:
    if android and (t := _android_task(source_set)):
        return t
    if source_set == "main" or "test" not in source_set.lower() or source_set == "testFixtures":
        raise TestTargetError(f"'{source_set}' is not a test source set")
    return source_set


def _derive_fqcn(text: str, rel_in_set: Tuple[str, ...], stem: str) -> str:
    m = _PACKAGE.search(text)
    if m:
        pkg = m.group(1).replace("`", "")
    else:
        parts = list(rel_in_set[:-1])
        if parts and parts[0] in LANGUAGE_DIRS:
            parts = parts[1:]
        pkg = ".".join(parts)
    return f"{pkg}.{stem}" if pkg else stem


def _brace_delta(line: str) -> int:
    line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`', "", line)
    return line.count("{") - line.count("}")


def _method_name(m: re.Match) -> str:
    return next(g for g in m.groups() if g)


_CLASS_DECL = re.compile(r"\b(?:class|interface|object|enum|record)\s+(\w+)")


def _annotated_as_test(lines: List[str], decl: int) -> bool:
    """True if the declaration on line index ``decl`` carries a test annotation.

    Looks at the declaration line and upwards through its annotations (which may span
    lines), stopping at the previous declaration, statement or closing brace, so a
    helper that follows a short test is not taken for a test.
    """
    if _TEST_ANNOTATION.search(lines[decl]):
        return True
    for i in range(decl - 1, max(-1, decl - 30), -1):
        line = lines[i].strip()
        if _METHOD_DECL.search(line) or _CLASS_DECL.search(line):
            return False  # the previous declaration, even one annotated on its own line
        if _TEST_ANNOTATION.search(line):
            return True
        if line.startswith("@"):
            continue
        if line == "}" or line.endswith((";", "{")):
            return False
    return False


def _scan_methods(text: str, spock: bool = False) -> Tuple[List[dict], List[Tuple[int, int, List[str]]]]:
    """Test methods and class bodies of a source file.

    Returns (methods, classes): methods are ``{name, start, end, classes}`` with 1-based
    inclusive lines and the chain of enclosing class names; classes are
    ``(start, end, chain)`` for every class body.
    """
    lines = text.splitlines()
    methods: List[dict] = []
    classes: List[Tuple[int, int, List[str]]] = []
    open_classes: List[List] = []  # [name, depth before its body, start line, body opened]
    depth = 0
    for i, src in enumerate(lines):
        m = _METHOD_DECL.search(src)
        class_m = None if m else _CLASS_DECL.search(re.sub(r"//.*", "", src))
        if class_m:
            open_classes.append([class_m.group(1), depth, i + 1, False])
        if m:
            tagged = _annotated_as_test(lines, i) or (spock and (m.group(3) or m.group(4)) is not None)
            if tagged:
                end, d, started = i, 0, False
                for j in range(i, len(lines)):
                    d += _brace_delta(lines[j])
                    started = started or "{" in lines[j]
                    end = j
                    if started and d <= 0:
                        break
                methods.append({"name": _method_name(m), "start": i + 1, "end": end + 1,
                                "classes": [c[0] for c in open_classes]})
        depth += _brace_delta(src)
        for entry in open_classes:
            if depth > entry[1]:
                entry[3] = True
        while open_classes and open_classes[-1][3] and depth <= open_classes[-1][1]:
            name, _, start, _ = open_classes.pop()
            classes.append((start, i + 1, [c[0] for c in open_classes] + [name]))
    for name, _, start, _ in reversed(open_classes):  # unbalanced braces: close at end of file
        classes.append((start, len(lines), [name]))
    return methods, classes


def find_enclosing_test_method(text: str, line: int, spock: bool = False) -> Optional[str]:
    """Return the test method whose body contains 1-based `line`, else None."""
    methods, _ = _scan_methods(text, spock)
    return next((m["name"] for m in methods if m["start"] <= line <= m["end"]), None)


def _class_chain(text: str, stem: str, method: Optional[str], line: Optional[int], spock: bool) -> List[str]:
    """Nested classes (inside the file's own class) that hold the target, outermost first."""
    methods, classes = _scan_methods(text, spock)
    chain: List[str] = []
    if line is not None:
        hit = next((m for m in methods if m["start"] <= line <= m["end"]), None)
        if hit:
            chain = hit["classes"]
        else:  # not in a test method: the innermost class body around the line
            around = [c for c in classes if c[0] <= line <= c[1]]
            chain = max(around, key=lambda c: len(c[2]))[2] if around else []
    elif method:
        named = [m for m in methods if m["name"] == method]
        if len(named) == 1:
            chain = named[0]["classes"]
    return chain[1:] if chain[:1] == [stem] else []


def resolve_test_target(project_dir: str, file: str, method: Optional[str] = None,
                        line: Optional[int] = None) -> dict:
    root = Path(project_dir).resolve()
    path = Path(file)
    path = (path if path.is_absolute() else root / path).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise TestTargetError(f"{file} is outside the project {root}") from None
    if path.suffix not in TEST_EXTENSIONS:
        raise TestTargetError(f"{path.name} is not a Java/Kotlin/Groovy/Scala source file")
    if not path.is_file():
        raise TestTargetError(f"{file} does not exist")

    _, modules, _, _ = parse_settings(str(root))
    module, module_dir = _find_module(root, path, modules)
    rel = path.relative_to(module_dir).parts
    if len(rel) < 3 or rel[0] != "src":
        raise TestTargetError(f"{path.name} is not under src/<sourceSet>/ of module {module}")
    source_set = rel[1]

    warnings: List[str] = []
    build = find_file(module_dir, BUILD_FILES)
    build_text = read_text(build, warnings) if build else None
    android = bool(build_text) and is_android(detect_plugins(build_text))
    task_name = _task_name(source_set, android)

    text = read_text(path, warnings)
    if text is None:
        raise TestTargetError(f"Could not read {path}")
    fqcn = _derive_fqcn(text, rel[2:], path.stem)
    spock = path.suffix == ".groovy"
    if method is None and line is not None:
        method = find_enclosing_test_method(text, line, spock=spock)
    # A test in a nested class (JUnit 5 @Nested) is Outer$Inner to Gradle's --tests filter.
    nested = _class_chain(text, path.stem, method, line, spock)
    if nested:
        fqcn = "$".join([fqcn, *nested])

    task = f":{task_name}" if module == ":" else f"{module}:{task_name}"
    if task_name == "connectedDebugAndroidTest":
        selector = fqcn + (f"#{method}" if method else "")
        args = [task, f"-Pandroid.testInstrumentationRunnerArguments.class={selector}"]
    else:
        args = [task, "--tests", fqcn + (f".{method}" if method else "")]
    return {"module": module, "task": task, "class": fqcn, "method": method, "args": args}
