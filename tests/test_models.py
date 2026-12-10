from datetime import timedelta, timezone

from app.models import (
    DHAKA_TZ,
    EVENT_TYPES,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    json_type_name,
    typed_key,
)


def test_constants_and_typed_key():
    assert DHAKA_TZ == timezone(timedelta(hours=6))
    assert len(EVENT_TYPES) == 15
    assert MONEY_IN_TYPES == {"SALARY_CREDIT", "REMITTANCE_IN"}
    assert MONEY_OUT_TYPES == {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
    assert typed_key(True) != typed_key(1)
    assert typed_key(False) != typed_key(0)
    assert typed_key("1") != typed_key(1)
    assert len({typed_key(True), typed_key(1), typed_key("1")}) == 3
    assert json_type_name(True) == "bool"
    assert json_type_name(1) == "int"
