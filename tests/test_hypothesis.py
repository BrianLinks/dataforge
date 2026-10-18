"""Shrinking property tests; skipped automatically when ``hypothesis`` is not installed."""
import unittest

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover - exercised only without the dev extras
    given = None


@unittest.skipIf(given is None, "hypothesis not installed")
class HypothesisProperties(unittest.TestCase):
    def test_integer_round_trip(self):
        from dataforge.schema import coerce

        @settings(max_examples=200)
        @given(st.integers(min_value=-10**15, max_value=10**15))
        def prop(n):
            assert coerce("integer", str(n)) == n

        prop()

    def test_dsl_never_executes_arbitrary_text(self):
        from dataforge.checks.dsl import compile_rule
        from dataforge.errors import DataForgeError

        @settings(max_examples=300)
        @given(st.text(max_size=60))
        def prop(src):
            try:
                compile_rule(src)
            except DataForgeError:
                pass  # rejected cleanly; anything else would be a bug

        prop()

    def test_chunking_preserves_items(self):
        from dataforge.ingest import chunked

        @settings(max_examples=200)
        @given(st.lists(st.integers()), st.integers(min_value=1, max_value=20))
        def prop(items, size):
            assert [x for c in chunked(items, size) for x in c] == items

        prop()

    def test_psi_is_zero_against_itself(self):
        from dataforge.checks import build_profile, psi

        @settings(max_examples=100)
        @given(st.lists(st.floats(min_value=-1e6, max_value=1e6, allow_nan=False), min_size=20, max_size=300))
        def prop(values):
            assert psi(build_profile(values), values) < 1e-6 or len(set(values)) < 3

        prop()


if __name__ == "__main__":
    unittest.main()
