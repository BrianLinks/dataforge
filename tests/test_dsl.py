import unittest
from datetime import date, datetime

from dataforge.checks.dsl import RuleEvalError, compile_rule
from dataforge.errors import RuleSyntaxError
from tests.props import forall


def ev(src, **row):
    return compile_rule(src).evaluate(row)


class DslTests(unittest.TestCase):
    def test_arithmetic_precedence(self):
        self.assertTrue(ev("1 + 2 * 3 == 7"))
        self.assertTrue(ev("(1 + 2) * 3 == 9"))
        self.assertTrue(ev("-2 * -3 == 6"))
        self.assertTrue(ev("10 % 4 == 2"))
        self.assertTrue(ev("7 / 2 == 3.5"))

    def test_boolean_logic(self):
        self.assertTrue(ev("a > 1 and b < 5", a=2, b=3))
        self.assertFalse(ev("a > 1 and b < 5", a=2, b=9))
        self.assertTrue(ev("not (a > 1) or b == 3", a=2, b=3))
        self.assertTrue(ev("true and not false"))

    def test_strings_and_functions(self):
        self.assertTrue(ev("lower(s) == 'abc'", s="ABC"))
        self.assertTrue(ev("len(trim(s)) == 2", s="  hi "))
        self.assertTrue(ev("startswith(s, 'a') and endswith(s, 'c')", s="abc"))
        self.assertTrue(ev("contains(s, \"b\")", s="abc"))
        self.assertTrue(ev("'it\\'s' == s", s="it's"))
        self.assertTrue(ev("round(x, 1) == 2.5", x=2.46))
        self.assertTrue(ev("coalesce(a, b, 3) == 3", a=None, b=None))
        self.assertTrue(ev("min(a, b) == 1 and max(a, b) == 4", a=4, b=1))

    def test_dates(self):
        self.assertTrue(ev("end >= start", start=date(2026, 1, 1), end=date(2026, 1, 2)))
        self.assertTrue(ev("start < date('2026-06-01')", start=date(2026, 1, 1)))
        self.assertTrue(ev("days_between(b, a) == 2", a=datetime(2026, 1, 1), b=datetime(2026, 1, 3)))

    def test_null_semantics(self):
        self.assertIsNone(ev("a > 1", a=None))
        self.assertIsNone(ev("a + 1 == 2", a=None))
        self.assertTrue(ev("is_null(a)", a=None))
        self.assertTrue(ev("a > 1 or b == 2", a=None, b=2))      # decided by the other side
        self.assertFalse(ev("a > 1 and b == 2", a=None, b=3))
        self.assertIsNone(ev("a > 1 and b == 2", a=None, b=2))   # genuinely unknown

    def test_runtime_errors(self):
        with self.assertRaisesRegex(RuleEvalError, "division by zero"):
            ev("1 / a == 1", a=0)
        with self.assertRaisesRegex(RuleEvalError, "cannot apply"):
            ev("a + 1 == 2", a="x")
        with self.assertRaisesRegex(RuleEvalError, "unknown field"):
            ev("ghost == 1")

    def test_function_and_unary_type_errors_are_rule_errors(self):
        for src, row in [("len(a) > 1", {"a": 5}), ("lower(a) == 'x'", {"a": 3}), ("upper(a) == 'x'", {"a": 1.5}),
                         ("-a == 1", {"a": "text"}), ("date(a) > date('2020-01-01')", {"a": "not a date"}),
                         ("contains(a, 'x')", {"a": 12}), ("startswith(a, 1)", {"a": "s"}),
                         ("round(a) == 1", {"a": "s"}), ("days_between(a, a) > 0", {"a": 5})]:
            with self.subTest(src=src), self.assertRaises(RuleEvalError):
                ev(src, **row)

    def test_overflow_is_a_rule_error(self):
        with self.assertRaisesRegex(RuleEvalError, "cannot apply"):
            ev("a / 1 > 0", a=10 ** 400)  # int/int too large for a float raises OverflowError in Python

    def test_syntax_errors(self):
        for bad in ["a >", "(a", "a b", "1 +", "foo(1)", "len()", "len(1, 2)", "a @ b", "", "and"]:
            with self.subTest(bad=bad), self.assertRaises(RuleSyntaxError):
                compile_rule(bad)
        with self.assertRaisesRegex(RuleSyntaxError, "longer than"):
            compile_rule("1 == 1 " + "and 1 == 1 " * 200)
        with self.assertRaisesRegex(RuleSyntaxError, "nested too deeply"):
            compile_rule("(" * 100 + "1" + ")" * 100)

    def test_cannot_escape_to_python(self):
        for evil in ["__import__('os')", "a.__class__", "open('/etc/passwd')", "[x for x in y]"]:
            with self.subTest(evil=evil), self.assertRaises(RuleSyntaxError):
                compile_rule(evil)

    def test_field_extraction(self):
        self.assertEqual(compile_rule("a + b > len(c)").fields, frozenset({"a", "b", "c"}))

    def test_arithmetic_matches_python_property(self):
        def gen(r):
            return r.randint(-50, 50), r.randint(1, 50), r.randint(-50, 50)

        def prop(case):
            a, b, c = case
            self.assertEqual(ev("a + b * c - a % b == r", a=a, b=b, c=c, r=a + b * c - a % b), True)

        forall(gen, prop)

    def test_comparison_trichotomy_property(self):
        def prop(case):
            a, b = case
            flags = [ev("a < b", a=a, b=b), ev("a == b", a=a, b=b), ev("a > b", a=a, b=b)]
            self.assertEqual(sum(flags), 1)

        forall(lambda r: (r.randint(-9, 9), r.randint(-9, 9)), prop)


if __name__ == "__main__":
    unittest.main()
