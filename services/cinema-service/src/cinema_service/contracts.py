"""Shared live sales facts; SalesSnapshot is retained for offline historical import only."""
from pydantic import Field
from cinema_platform.sales_contracts import SalesRead, SalesSeat, SalesRoom, SalesTheater, _SalesFacts


class SalesSnapshot(_SalesFacts):
    sales_version: int = Field(gt=0)


def normalize_snapshot(payload):
    if isinstance(payload,dict): return {k:v for k,v in payload.items() if k!='catalog_binding_id'}
    return payload
