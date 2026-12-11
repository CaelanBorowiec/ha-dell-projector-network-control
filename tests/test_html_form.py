"""Browser-compatible parsing and serialization of projector forms."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from urllib.parse import urlencode

import pytest

_PKG = Path(__file__).resolve().parents[1] / "custom_components" / "dell_projector"
if "dell_projector" not in sys.modules:
    _dell = types.ModuleType("dell_projector")
    _dell.__path__ = [str(_PKG)]
    _dell.__package__ = "dell_projector"
    sys.modules["dell_projector"] = _dell

from dell_projector.html_form import HtmlForm  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"

# docs/PROTOCOL.md captured a lamp-on Power OFF post. The select for PrjSRC
# had nothing chosen, so a browser submits its first option (0).
LAMP_ON_HTML = """
<form>
<input type="hidden" name="PJSTATE" value="1">
<input type="hidden" name="DSP_SOURCE" value="121">
<input type="hidden" name="ERRORSTA" value="">
<input type="hidden" name="FREEZE0" value="">
<input type="hidden" name="HIDE0" value="170">
<input type="text" name="PJSTATE2" value="Lamp ON ">
<input type="submit" name="PowerOn" value="Power ON ">
<input type="submit" name="PowerOff" value="Power OFF ">
<select name="PwSave">
<option value="99">Select</option>
<option value="0" selected>Off</option>
</select>
<input type="submit" name="btnPwSave" value="Submit ">
<input type="text" name="LAMPHR" value="923 hr.">
<input type="text" name="ERRORSTA2" value="">
<input type="radio" name="ecoMode" value="28">
<input type="radio" name="ecoMode" value="27" checked>
<input type="submit" name="btnECOMode" value="Submit ">
<select name="PrjMode">
<option value="99">Select</option>
<option value="1" selected>Front ceiling</option>
</select>
<input type="submit" name="btnPrjMode" value="Submit ">
<select name="PrjSRC">
<option value="0">Select</option>
<option value="119">HDMI-A</option>
</select>
<input type="submit" name="btnSource" value="Submit ">
<select name="VideoMode">
<option value="99">Select</option>
<option value="1" selected>Bright</option>
</select>
<input type="submit" name="btnVideo" value="Submit ">
<input type="radio" name="hide" value="85">
<input type="radio" name="hide" value="170" checked>
<input type="submit" name="btnHide" value="Submit ">
<input type="radio" name="Aspect" value="1">
<input type="radio" name="Aspect" value="2">
<input type="radio" name="Aspect" value="3" checked>
<input type="submit" name="btnAspect" value="Submit ">
<input type="text" name="Bright" value="50">
<input type="submit" name="btnBright" value="Submit ">
<input type="text" name="Contrast" value="50">
<input type="submit" name="btnContrast" value="Submit ">
<input type="submit" name="btnAutoAdj" value="Auto Adjust ">
<input type="submit" name="btnReset" value="Factory Reset ">
<input type="text" name="Volume" value="12">
<input type="submit" name="btnVol" value="Submit">
</form>
"""

POWER_OFF_BODY = (
    "PJSTATE=1&DSP_SOURCE=121&ERRORSTA=&FREEZE0=&HIDE0=170&PJSTATE2=Lamp+ON+"
    "&PowerOff=Power+OFF+&PwSave=0&LAMPHR=923+hr.&ERRORSTA2=&ecoMode=27"
    "&PrjMode=1&PrjSRC=0&VideoMode=1&hide=170&Aspect=3&Bright=50&Contrast=50"
    "&Volume=12"
)
VOLUME_BODY = (
    "PJSTATE=1&DSP_SOURCE=121&ERRORSTA=&FREEZE0=&HIDE0=170&PJSTATE2=Lamp+ON+"
    "&PwSave=0&LAMPHR=923+hr.&ERRORSTA2=&ecoMode=27&PrjMode=1&PrjSRC=0"
    "&VideoMode=1&hide=170&Aspect=3&Bright=50&Contrast=50&Volume=12"
    "&btnVol=Submit"
)


def test_protocol_power_off_payload() -> None:
    """The lamp-on Power OFF example in docs/PROTOCOL.md."""
    form = HtmlForm(LAMP_ON_HTML)
    assert urlencode(form.serialize("PowerOff")) == POWER_OFF_BODY


def test_protocol_volume_payload_and_override() -> None:
    """The volume curl example, plus a brightness override at the text field."""
    form = HtmlForm(LAMP_ON_HTML)
    assert urlencode(form.serialize("btnVol")) == VOLUME_BODY
    body = urlencode(form.serialize("btnVol", {"Bright": "55", "Volume": "12"}))
    assert "Bright=55" in body
    assert "Volume=12" in body
    assert "btnVol=Submit" in body
    assert "btnBright" not in body
    assert "PowerOff" not in body


def test_radio_override_keeps_the_checked_controls_position() -> None:
    html = """
    <input type="text" name="before" value="1">
    <input type="radio" name="ecoMode" value="28">
    <input type="text" name="mid" value="2">
    <input type="radio" name="ecoMode" value="27" checked>
    <input type="text" name="after" value="3">
    <input type="submit" name="btnECOMode" value="Submit ">
    """
    form = HtmlForm(html)
    assert [name for name, _value in form.serialize("btnECOMode")] == [
        "before",
        "mid",
        "ecoMode",
        "after",
        "btnECOMode",
    ]
    overridden = [
        name for name, _value in form.serialize("btnECOMode", {"ecoMode": "28"})
    ]
    assert overridden == ["before", "ecoMode", "mid", "after", "btnECOMode"]


def test_unchecked_radios_and_unselected_options() -> None:
    html = """
    <input type="hidden" name="PJSTATE" value="0">
    <input type="radio" name="ecoMode" value="28">
    <input type="radio" name="ecoMode" value="27">
    <select name="PwSave">
    <option value="99">Select</option>
    <option value="0">Off</option>
    </select>
    <input type="submit" name="PowerOn" value="Power ON ">
    """
    form = HtmlForm(html)
    assert form.checked("ecoMode") is None
    assert form.selected("PwSave") is None
    assert form.options("PwSave") == [("99", "Select"), ("0", "Off")]
    pairs = form.serialize("PowerOn")
    assert ("ecoMode", "28") not in pairs
    assert ("PwSave", "99") in pairs
    assert ("PowerOn", "Power ON ") in pairs


def test_unknown_submit_button() -> None:
    with pytest.raises(ValueError, match="Unknown submit button"):
        HtmlForm('<input type="submit" name="PowerOn" value="Power ON ">').serialize(
            "btnVol"
        )


def test_script_contents_are_not_controls() -> None:
    html = """
    <script>document.form1.ERRORSTA.value</script>
    <input type="hidden" name="ERRORSTA" value="Standby ">
    <input type="submit" name="PowerOn" value="Power ON ">
    """
    form = HtmlForm(html)
    assert form.value("ERRORSTA") == "Standby "


def test_standby_fixture_omits_unchecked_radios() -> None:
    path = FIXTURES / "status_standby.htm"
    if not path.exists():
        pytest.skip("standby fixture is captured by tools/probe.py")
    form = HtmlForm(path.read_text(encoding="utf-8"))
    assert form.checked("ecoMode") is None
    assert form.checked("hide") is None
    assert form.checked("Aspect") is None
    assert form.selected("PwSave") is None
    assert form.selected("VideoMode") is None
    names = [name for name, _value in form.serialize("PowerOn")]
    assert "ecoMode" not in names
    assert "hide" not in names
    assert "Aspect" not in names
    assert names.count("PowerOn") == 1
    assert "PowerOff" not in names
    assert "btnReset" not in names
    assert form.value("PJSTATE2") == "Standby "


def _assert_live_controls(path: Path) -> None:
    form = HtmlForm(path.read_text(encoding="utf-8"))
    power = form.value("PJSTATE2")
    assert power is not None
    folded = power.strip().lower()
    assert (
        folded.startswith("lamp")
        or "power saving" in folded
        or folded.startswith("warm")
    )
    assert form.checked("ecoMode") in {"27", "28"}
    assert form.checked("hide") in {"85", "170"}
    assert form.checked("Aspect") in {"1", "2", "3"}
    names = [name for name, _value in form.serialize("btnVol")]
    assert "ecoMode" in names
    assert "hide" in names
    assert "Aspect" in names
    assert names[-1] == "btnVol"
    assert "btnBright" not in names


def test_lamp_on_fixture_includes_checked_radios() -> None:
    path = FIXTURES / "status_on.htm"
    if not path.exists():
        pytest.skip("lamp-on fixture is captured by tools/probe.py")
    _assert_live_controls(path)


def test_power_saving_fixture_includes_checked_radios() -> None:
    path = FIXTURES / "status_power_saving.htm"
    if not path.exists():
        pytest.skip("power-saving fixture is captured by tools/probe.py")
    _assert_live_controls(path)
