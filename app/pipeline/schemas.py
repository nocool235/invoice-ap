"""Pydantic schemas Claude must fill (structured outputs)."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    quantity: Optional[float] = None
    unit_price: Optional[float] = None
    line_total: Optional[float] = None


class FieldConfidence(BaseModel):
    """0.0-1.0 per field. 0 when the field is absent."""
    vendor_name: float
    invoice_number: float
    invoice_date: float
    po_number: float
    currency: float
    line_items: float
    totals: float


class InvoiceExtraction(BaseModel):
    document_type: str = Field("invoice", description="'invoice', 'credit_note', 'debit_note' or 'proforma', "
                                                      "from the document's printed title")
    vendor_name: Optional[str] = Field(None, description="Seller issuing the invoice (not the bill-to party)")
    vendor_tax_id: Optional[str] = Field(None, description="Seller GSTIN / VAT / tax ID as printed")
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = Field(None, description="ISO YYYY-MM-DD")
    po_number: Optional[str] = Field(None, description="Only if explicitly printed as a PO reference")
    currency: Optional[str] = Field(None, description="ISO code, e.g. INR")
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: Optional[float] = Field(None, description="Sum of the line items, before any discount, as printed")
    discount: Optional[float] = Field(None, description="Discount deducted before tax, as a positive number")
    round_off: Optional[float] = Field(None, description="Printed round-off adjustment, signed (+0.15 / -0.40)")
    tax: Optional[float] = Field(None, description="Sum of all printed tax lines (CGST+SGST+IGST...)")
    total: Optional[float] = None
    confidence: FieldConfidence
    fields_not_found: list[str] = Field(default_factory=list)
    document_quality: str = Field(description="'digital' for machine text, 'scanned' for an image/scan")
    notes: Optional[str] = Field(None, description="Anything an AP clerk should know (illegible areas etc.)")


class PoSuggestion(BaseModel):
    po_number: Optional[str] = Field(None, description="One PO from the candidate list, or null")
    confidence: float
    reasoning: str


class Explanation(BaseModel):
    summary: str
