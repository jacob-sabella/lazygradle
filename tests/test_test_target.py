from pathlib import Path

import pytest

from gradle.test_target import TestTargetError, find_enclosing_test_method, resolve_test_target

FIXTURE = Path(__file__).parent / "fixtures" / "sample-project"

JAVA = """package com.x;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void first() {
        int a = 1;
    }

    @Test
    @DisplayName("x")
    public void second() {
        if (true) {
            call("}");
        }
    }

    void helper() {
    }
}
"""

KOTLIN = """package com.k

class BarTest {
    @Test
    fun `does a thing`() {
        val x = 1
    }
}
"""


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make(tmp_path: Path) -> Path:
    write(tmp_path / "settings.gradle", "include ':app', ':lib:core'")
    write(tmp_path / "build.gradle", "")
    write(tmp_path / "app/build.gradle", "")
    write(tmp_path / "lib/core/build.gradle.kts", "")
    return tmp_path


def test_submodule_java(tmp_path):
    make(tmp_path)
    f = write(tmp_path / "app/src/test/java/com/x/FooTest.java", JAVA)
    r = resolve_test_target(str(tmp_path), str(f), method="first")
    assert r == {"module": ":app", "task": ":app:test", "class": "com.x.FooTest",
                 "method": "first", "args": [":app:test", "--tests", "com.x.FooTest.first"]}


def test_class_only(tmp_path):
    make(tmp_path)
    f = write(tmp_path / "app/src/test/java/com/x/FooTest.java", JAVA)
    r = resolve_test_target(str(tmp_path), "app/src/test/java/com/x/FooTest.java")
    assert r["method"] is None
    assert r["args"] == [":app:test", "--tests", "com.x.FooTest"]
    assert f.exists()


def test_root_module(tmp_path):
    make(tmp_path)
    write(tmp_path / "src/test/java/com/x/FooTest.java", JAVA)
    r = resolve_test_target(str(tmp_path), "src/test/java/com/x/FooTest.java")
    assert r["module"] == ":"
    assert r["task"] == ":test"
    assert r["args"][0] == ":test"


def test_nested_kotlin_module_and_backticks(tmp_path):
    make(tmp_path)
    write(tmp_path / "lib/core/src/test/kotlin/com/k/BarTest.kt", KOTLIN)
    r = resolve_test_target(str(tmp_path), "lib/core/src/test/kotlin/com/k/BarTest.kt", line=6)
    assert r["module"] == ":lib:core"
    assert r["method"] == "does a thing"
    assert r["args"] == [":lib:core:test", "--tests", "com.k.BarTest.does a thing"]


def test_line_lookup():
    assert find_enclosing_test_method(JAVA, 8) == "first"
    assert find_enclosing_test_method(JAVA, 15) == "second"
    assert find_enclosing_test_method(JAVA, 19) is None  # helper, not a test
    assert find_enclosing_test_method(JAVA, 5) is None   # class body
    assert find_enclosing_test_method(KOTLIN, 6) == "does a thing"


def test_fqcn_fallback_without_package(tmp_path):
    make(tmp_path)
    write(tmp_path / "app/src/test/java/com/y/NoPkgTest.java", "class NoPkgTest {}\n")
    r = resolve_test_target(str(tmp_path), "app/src/test/java/com/y/NoPkgTest.java")
    assert r["class"] == "com.y.NoPkgTest"


def test_integration_test_source_set(tmp_path):
    make(tmp_path)
    write(tmp_path / "app/src/integrationTest/java/com/x/ItTest.java", "package com.x;\nclass ItTest {}\n")
    r = resolve_test_target(str(tmp_path), "app/src/integrationTest/java/com/x/ItTest.java")
    assert r["task"] == ":app:integrationTest"


def test_android(tmp_path):
    write(tmp_path / "settings.gradle.kts", 'include(":droid")')
    write(tmp_path / "droid/build.gradle.kts", 'plugins { id("com.android.application") }')
    write(tmp_path / "droid/src/test/java/a/UnitTest.kt", "package a\nclass UnitTest\n")
    write(tmp_path / "droid/src/androidTest/java/a/InstrTest.kt", "package a\nclass InstrTest\n")
    assert resolve_test_target(str(tmp_path), "droid/src/test/java/a/UnitTest.kt")["task"] == ":droid:testDebugUnitTest"
    r = resolve_test_target(str(tmp_path), "droid/src/androidTest/java/a/InstrTest.kt", method="m")
    assert r["task"] == ":droid:connectedDebugAndroidTest"
    assert r["args"][1].endswith("class=a.InstrTest#m")


def test_projectdir_override(tmp_path):
    write(tmp_path / "settings.gradle", "include ':svc'\nproject(':svc').projectDir = file('services/svc')")
    write(tmp_path / "services/svc/build.gradle", "")
    write(tmp_path / "services/svc/src/test/java/p/ATest.java", "package p;\nclass ATest {}")
    assert resolve_test_target(str(tmp_path), "services/svc/src/test/java/p/ATest.java")["module"] == ":svc"


def test_groovy_spock(tmp_path):
    make(tmp_path)
    write(tmp_path / "app/src/test/groovy/s/ASpec.groovy",
          'package s\nclass ASpec extends Specification {\n  def "adds numbers"() {\n    expect: 1\n  }\n}\n')
    r = resolve_test_target(str(tmp_path), "app/src/test/groovy/s/ASpec.groovy", line=4)
    assert r["method"] == "adds numbers"


def test_errors(tmp_path):
    make(tmp_path)
    write(tmp_path / "app/src/main/java/com/x/Foo.java", "package com.x; class Foo {}")
    write(tmp_path / "app/src/test/resources/a.txt", "x")
    write(tmp_path / "app/README.md", "x")
    for bad in ("app/src/main/java/com/x/Foo.java", "app/src/test/resources/a.txt",
                "app/README.md", "app/src/test/java/Missing.java"):
        with pytest.raises(TestTargetError):
            resolve_test_target(str(tmp_path), bad)
    with pytest.raises(ValueError):
        resolve_test_target(str(tmp_path), "/etc/passwd")


def test_fixture_project_readonly():
    with pytest.raises(TestTargetError):
        resolve_test_target(str(FIXTURE), "build.gradle")


NESTED = """package p;

class OuterTest {
    @Test void a() { foo(); }

    private void helper() {
        bar();
    }

    @ParameterizedTest
    @CsvSource({
        "1,2",
    })
    void table(int x) {
        baz();
    }

    @Nested
    class Inner {
        @Test
        void works() {
            qux();
        }
    }
}
"""


def test_helper_after_a_one_line_test_is_not_a_test():
    assert find_enclosing_test_method(NESTED, 4) == "a"
    assert find_enclosing_test_method(NESTED, 7) is None
    assert find_enclosing_test_method(NESTED, 15) == "table"  # multi-line annotation above it


def test_nested_class_becomes_outer_dollar_inner(tmp_path):
    (tmp_path / "settings.gradle").write_text("")
    (tmp_path / "build.gradle").write_text("")
    path = tmp_path / "src/test/java/p/OuterTest.java"
    path.parent.mkdir(parents=True)
    path.write_text(NESTED)
    by_line = resolve_test_target(str(tmp_path), str(path), line=22)
    assert by_line["args"] == [":test", "--tests", "p.OuterTest$Inner.works"]
    by_name = resolve_test_target(str(tmp_path), str(path), method="works")
    assert by_name["class"] == "p.OuterTest$Inner"
    in_class_body = resolve_test_target(str(tmp_path), str(path), line=19)
    assert in_class_body["args"] == [":test", "--tests", "p.OuterTest$Inner"]
    in_helper = resolve_test_target(str(tmp_path), str(path), line=7)
    assert in_helper["args"] == [":test", "--tests", "p.OuterTest"], "falls back to the whole class"
    top_level = resolve_test_target(str(tmp_path), str(path), line=4)
    assert top_level["args"] == [":test", "--tests", "p.OuterTest.a"]
