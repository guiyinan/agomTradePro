"""Accept data declarations only, never JavaScript execution."""

from decimal import Decimal

import pytest

from scripts.parse_fund_nav_declarations import nav_declaration

_CODE = 'var fS_code = "000000";'
_TREND = 'var Data_netWorthTrend = [{"x":123,"y":1.234567}];'


@pytest.mark.parametrize("sep", ["\n", "", "/* comment */", "\r\n\t", "// note\n"])
def test_compact_nav_preserves_original_spans(sep: str) -> None:
    text = sep.join(
        [
            'var name="/* value; var fS_code */";',
            _CODE,
            _TREND,
            "var swithSameType = [['a','b'],['c','d']];",
        ]
    )
    assert nav_declaration(text, "fS_code")[0] == "000000"
    value, start, end = nav_declaration(text, "Data_netWorthTrend")
    assert value == [{"x": 123, "y": Decimal("1.234567")}]
    assert text[start:end] == '[{"x":123,"y":1.234567}]'


@pytest.mark.parametrize(
    "text",
    [
        _CODE + _TREND + _CODE,
        _CODE + _TREND + _TREND,
        _CODE + "/*" + _TREND + "*/",
        _CODE + _TREND[:-1],
        _CODE + _TREND + "alert(1);",
        _CODE + _TREND + "var swithSameType=[['a',run()]];",
        _CODE + _TREND + "var swithSameType=[['a']];var other=1;",
        _CODE + _TREND + "/*unterminated",
        _CODE + _TREND.replace("1.234567", "NaN"),
        _CODE + _TREND.replace("1.234567", '1,"y":2'),
        _CODE + _TREND.replace('{"x":123,"y":1.234567}', "'not a row'"),
        _CODE + "var Data_netWorthTrend = func();",
        _CODE + "var Data_netWorthTrend = [] || [];",
    ],
)
def test_ambiguous_or_executable_nav_is_blocked(text: str) -> None:
    with pytest.raises(ValueError):
        nav_declaration(text, "Data_netWorthTrend")
