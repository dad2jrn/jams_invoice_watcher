import { useEffect, useMemo, useRef, useState } from 'react';
import './App.css';
import type { InvoiceCheckResponse, InvoiceStreamEvent } from './types';

interface CheckResult {
  data?: InvoiceCheckResponse;
  error?: string;
}

interface StatusEntry {
  label: string;
  status: 'in_progress' | 'success' | 'failure';
  detail?: string | null;
}

const formatDateTime = (value?: string) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
};

const statusText: Record<StatusEntry['status'], string> = {
  in_progress: 'In progress',
  success: 'Successful',
  failure: 'Failed'
};

export default function App() {
  const [isLoading, setIsLoading] = useState(false);
  const [result, setResult] = useState<CheckResult>({});
  const [statusEntries, setStatusEntries] = useState<StatusEntry[]>([]);
  const eventSourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    return () => {
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
      }
    };
  }, []);

  const handleCheck = () => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }

    setIsLoading(true);
    setResult({});
    setStatusEntries([]);

    const source = new EventSource('/api/check/stream');
    eventSourceRef.current = source;

    source.onmessage = (event) => {
      try {
        const message: InvoiceStreamEvent = JSON.parse(event.data);
        if (message.type === 'status') {
          setStatusEntries((prev) => {
            const index = prev.findIndex((entry) => entry.label === message.label);
            const nextEntry: StatusEntry = {
              label: message.label,
              status: message.status,
              detail: message.detail ?? null
            };
            if (index === -1) {
              return [...prev, nextEntry];
            }
            const updated = [...prev];
            updated[index] = nextEntry;
            return updated;
          });
        } else if (message.type === 'result') {
          setResult({ data: message.data });
          setIsLoading(false);
          source.close();
          eventSourceRef.current = null;
        } else if (message.type === 'error') {
          setResult({ error: message.message });
          setIsLoading(false);
          setStatusEntries((prev) => {
            const index = prev.findIndex((entry) => entry.label === 'Invoice check');
            const nextEntry: StatusEntry = {
              label: 'Invoice check',
              status: 'failure',
              detail: message.message
            };
            if (index === -1) {
              return [...prev, nextEntry];
            }
            const updated = [...prev];
            updated[index] = nextEntry;
            return updated;
          });
          source.close();
          eventSourceRef.current = null;
        }
      } catch (error) {
        setResult({ error: 'Failed to parse server response.' });
        setIsLoading(false);
        setStatusEntries((prev) => [
          ...prev,
          { label: 'Invoice check', status: 'failure', detail: 'Malformed stream payload' }
        ]);
        source.close();
        eventSourceRef.current = null;
      }
    };

    source.onerror = () => {
      setResult({ error: 'Connection lost while checking invoice.' });
      setIsLoading(false);
      setStatusEntries((prev) => [
        ...prev,
        { label: 'Connection', status: 'failure', detail: 'Connection lost while checking invoice.' }
      ]);
      source.close();
      eventSourceRef.current = null;
    };
  };

  const invoiceDetails = result.data?.invoice;

  const statusBadgeClass = useMemo(() => {
    if (!invoiceDetails) return 'badge';
    return invoiceDetails.is_paid ? 'badge badge--success' : 'badge badge--warning';
  }, [invoiceDetails]);

  return (
    <div className="app">
      <div className="card">
        <h1>JAMS Invoice Watcher</h1>
        <p className="description">
          Click the button below to check the latest payment status for the configured JAMS invoice.
        </p>
        <div className="action-bar">
          <button className="button" onClick={handleCheck} disabled={isLoading}>
            {isLoading ? 'Checking…' : 'Check Now'}
          </button>
          {invoiceDetails && (
            <div className="status-pill">
              <span className="status-label">Status</span>
              <span className={`status-value ${invoiceDetails.is_paid ? 'status-value--paid' : 'status-value--unpaid'}`}>
                {invoiceDetails.is_paid ? 'Paid' : 'Unpaid'}
              </span>
            </div>
          )}
        </div>

        {statusEntries.length > 0 && (
          <ul className="progress">
            {statusEntries.map((entry) => (
              <li key={entry.label} className={`progress-item status-${entry.status}`}>
                <span className="progress-label">{entry.label}</span>
                <span className="progress-status">… {statusText[entry.status]}</span>
              </li>
            ))}
          </ul>
        )}

        {result.error && <p className="error">{result.error}</p>}

        {result.data && (
          <div className="results">
            <p className="message">{result.data.message}</p>
            {invoiceDetails && (
              <dl className="details">
                <div>
                  <dt>Invoice Number</dt>
                  <dd>{invoiceDetails.invoice_number}</dd>
                </div>
                <div>
                  <dt>Portal Status</dt>
                  <dd className="muted">{invoiceDetails.status_text}</dd>
                </div>
                <div>
                  <dt>Amount Paid</dt>
                  <dd>{invoiceDetails.amount_paid_raw}</dd>
                </div>
                <div>
                  <dt>Days Since Invoice</dt>
                  <dd>{result.data.days_since_invoice}</dd>
                </div>
                <div>
                  <dt>Checked At</dt>
                  <dd>{formatDateTime(invoiceDetails.checked_at)}</dd>
                </div>
              </dl>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
