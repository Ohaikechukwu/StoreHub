import sys

sys.path.insert(0, ".")


def test_payment_settings_accept_multiple_named_patient_methods():
    from app.schemas.hospital import PaymentGatewaySettings

    settings = PaymentGatewaySettings.model_validate({
        "currency": "NGN",
        "methods": [
            {"id": "zenith-transfer", "name": "Zenith Bank transfer",
             "provider": "manual_bank_transfer", "merchant_name": "Example Hospital",
             "bank_name": "Zenith Bank", "account_number": "0123456789"},
            {"id": "access-transfer", "name": "Access Bank transfer",
             "provider": "manual_bank_transfer", "merchant_name": "Example Hospital",
             "bank_name": "Access Bank", "account_number": "1234567890"},
            {"id": "paystack-main", "name": "Paystack", "provider": "paystack",
             "secret_key": "sk_test_example"},
        ],
    })

    assert [item.id for item in settings.methods] == [
        "zenith-transfer", "access-transfer", "paystack-main"
    ]


def test_legacy_single_payment_configuration_is_presented_as_one_method():
    from app.api.hospital import _payment_methods

    methods = _payment_methods({"provider": "manual_bank_transfer", "bank_name": "GTBank"})

    assert methods == [{
        "id": "default", "name": "Bank transfer", "provider": "manual_bank_transfer",
        "active": True, "merchant_name": None, "bank_name": "GTBank", "account_number": None,
        "payment_note": None, "public_key": None, "secret_key": None, "webhook_secret": None,
    }]
