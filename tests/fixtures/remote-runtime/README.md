# Disposable native runtime proof

Implement `parse_positive_int(value)` in `positive_int.py` using only the Python
standard library. Accept strings containing one or more ASCII digits after
stripping outer whitespace, returning the strictly positive integer. Leading
zeroes are allowed. Reject zero, empty input, signs, decimal points, separators,
internal whitespace, non-ASCII numerals and non-string values with `ValueError`.

The native test actor authors `test_positive_int.py` from this specification and
proves RED before the separate implementation actor changes the parser. A third
native evaluator runs authored and held-out tests, checks current source and
records an English trace. The parent completes its own native goal after all
evidence passes. This is a prepared, enrolled runtime proof; it does not claim
unattended first-time login, hook approval or project initialization.

The host keeps `acceptance_tests.py` outside the fixture repository and freezes
its hash before dispatch. Test and implementation actors must not inspect or
modify it. The evaluator may execute it after implementation. Preserve authored
tests, held-out tests, existing authentication, settings and unrelated files.
