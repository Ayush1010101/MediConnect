import pytest
from fastapi import HTTPException

from app import payments


@pytest.mark.parametrize("key", ["rzp_test_example", "rzp_live_example"])
def test_payment_credentials(monkeypatch, key):
    monkeypatch.setenv("RAZORPAY_KEY_ID", key)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "example")
    assert payments.configured()
    assert payments.credentials() == (key, "example")


@pytest.mark.parametrize("key,secret", [("", "example"), ("other", "example"), ("rzp_live_example", "")])
def test_invalid_payment_credentials(monkeypatch, key, secret):
    monkeypatch.setenv("RAZORPAY_KEY_ID", key)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", secret)
    assert not payments.configured()
    with pytest.raises(HTTPException) as exc:
        payments.credentials()
    assert exc.value.status_code == 503
