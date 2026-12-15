from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Policy:
    version: str
    refund_days: int = 30
    late_return_days: int = 60
    defect_days: int = 365

    label_fee: Decimal = Decimal("8.00")
    incomplete_deduction: Decimal = Decimal("0.15")
    approval_limit: Decimal = Decimal("250.00")

    holiday_enabled: bool = False
    holiday_refund_days: int = 45
    late_credit_bonus: Decimal = Decimal("0.00")

    def return_window(self, delivery_date: date) -> int:
        month_day = (
            delivery_date.month,
            delivery_date.day,
        )

        if (
            self.holiday_enabled
            and (11, 15) <= month_day <= (12, 31)
        ):
            return self.holiday_refund_days

        return self.refund_days


BASE_POLICY = Policy(version="1.0.0")

HOLIDAY_POLICY = Policy(
    version="2.0.0",
    approval_limit=Decimal("150.00"),
    holiday_enabled=True,
    late_credit_bonus=Decimal("0.10"),
)