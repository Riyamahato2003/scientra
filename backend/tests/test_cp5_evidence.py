"""Exact quote matching regressions for retained source text."""

from app.cp5.evidence import exact_quote


def test_korvus_soft_hyphen_in_export_quote_does_not_block_capture() -> None:
    exported_quote = (
        "The \u00adHfO2 was deposited on LIG using an Ar flow rate of 40 SCCM, "
        "varying the deposition time for optimization. The RF power was set at 80 W "
        "for all deposition purposes."
    )
    captured_source = (
        "The HfO2 was deposited on LIG using an Ar flow rate of 40 SCCM, "
        "varying the deposition time for optimization. The RF power was set at 80 W "
        "for all deposition purposes."
    )

    # The exported claim keeps its original text; matching tolerates only this
    # discretionary formatting character in the comparison.
    assert "\u00ad" in exported_quote
    assert exact_quote(exported_quote, captured_source)
    assert exact_quote(captured_source, exported_quote)


def test_exact_quote_still_rejects_changes_to_meaningful_characters() -> None:
    source = "Pressure < 5 Torr; RF power was set at 80 W."

    assert not exact_quote("Pressure > 5 Torr; RF power was set at 80 W.", source)
    assert not exact_quote("Pressure < 6 Torr; RF power was set at 80 W.", source)
    assert not exact_quote("Pressure < 5 kPa; RF power was set at 80 W.", source)
    assert not exact_quote("Pressure < 5 Torr, RF power was set at 80 W.", source)
    assert not exact_quote("Pressure < 5 Torr; RF power was set at 80 V.", source)
