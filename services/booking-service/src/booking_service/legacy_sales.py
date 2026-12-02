"""Frozen sales input shape for offline historical fixtures; never used by runtime."""
from pydantic import Field
from cinema_platform.sales_contracts import _SalesFacts


class SalesSnapshot(_SalesFacts):
    sales_version: int = Field(gt=0)
