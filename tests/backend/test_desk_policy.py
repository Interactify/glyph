"""The rules that choose a fix's track — pure functions, so what decides "Glyph may merge this alone"
is code anyone can read, not a model's judgement."""
from glyph.github.desk_policy import categories, is_test_file


def test_test_files():
    assert is_test_file("tests/Feature/SaveTest.php")
    assert is_test_file("src/a.test.ts")
    assert is_test_file("backend/test_x.py")
    assert is_test_file("src/__tests__/b.js")
    assert is_test_file("pkg/a_test.go")
    assert not is_test_file("src/testing.ts")
    assert not is_test_file("app/Http/Login.php")


def test_categories():
    assert categories(["database/migrations/2026_x.php"]) == {"migrations"}
    assert categories(["app/Http/Controllers/Auth/LoginController.php"]) == {"auth"}
    assert categories(["package.json"]) == {"check-definition"}
    assert categories(["package-lock.json"]) == {"lockfile"}
    assert categories([".github/workflows/ci.yml"]) == {"ci"}
    assert categories(["src/Billing/Invoice.ts"]) == {"payment"}
    assert categories(["deploy.sh"]) == {"deploy"}
    assert categories([".env.example"]) == {"env"}
    assert categories(["README.md", "src/components/Button.tsx"]) == set()
