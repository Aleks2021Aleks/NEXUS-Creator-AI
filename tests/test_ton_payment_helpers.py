from backend.app.payments import (
    USDT_TON_MASTER,
    _micros_to_usdt,
    _raw_address,
)


def test_owner_ton_address_decodes_to_expected_raw_address():
    assert _raw_address("UQDSZ-PzGJ5aMUNJJ0QzS7Uyj4JbA-B1MlKJhiULGRCL9g2-") == (
        "0:d267e3f3189e5a3143492744334bb5328f825b03e07532528986250b19108bf6"
    )


def test_official_tether_ton_master_address_is_valid():
    assert _raw_address(USDT_TON_MASTER) == (
        "0:b113a994b5024a16719f69139328eb759596c38a25f59028b146fecdc3621dfe"
    )


def test_micro_usdt_format_uses_six_decimals():
    assert _micros_to_usdt(20_000_123) == "20.000123"
    assert _micros_to_usdt(199_000_999) == "199.000999"
