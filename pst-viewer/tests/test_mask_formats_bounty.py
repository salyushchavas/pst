"""Bounty h5: common ID formats mask.Masker lets through (each is sent to the AI as written)."""
import pytest

from pstviewer.mask import Masker
from pstviewer.textutil import clean_text


@pytest.mark.parametrize("text, secret", [
    ("SSN: 512–48–7730", "7730"),            # en dashes (Outlook/Word autocorrect)
    ("SSN: 512 48 7730", "7730"),            # non-breaking spaces (HTML mail)
    ("SSN: 512.48.7730", "7730"),                       # dots
    ("my SSN — 512 48 7730", "7730"),              # em dash after the label
    ("SSNs: 512487730, 623591842", "512487730"),        # plural label
    ("IBAN: DE89 3704 0044 0532 0130 00", "0532 0130"), # IBAN in its printed, grouped form
    ("Account Number: 1234 5678 9012", "5678 9012"),    # grouped account number
    ("Routing/Account: 021000021/12345678", "12345678"),  # two labels joined
    ("Card: 4111.1111.1111.1111", "4111.1111"),          # dotted card
])
def test_masker_masks_common_formats(text, secret):
    assert secret not in Masker().mask(clean_text(text))
