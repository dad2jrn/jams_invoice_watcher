export interface InvoiceDetails {
  invoice_number: string;
  status_text: string;
  amount_paid: number;
  amount_paid_raw: string;
  checked_at: string;
  is_paid: boolean;
}

export interface InvoiceCheckResponse {
  message: string;
  days_since_invoice: number;
  business_days_since_invoice: number;
  invoice: InvoiceDetails;
}

export type InvoiceStreamEvent =
  | { type: 'status'; label: string; status: 'in_progress' | 'success' | 'failure'; detail?: string | null }
  | { type: 'result'; data: InvoiceCheckResponse }
  | { type: 'error'; message: string };
