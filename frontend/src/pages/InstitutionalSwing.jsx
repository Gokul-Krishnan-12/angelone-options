import React, { useEffect, useState } from 'react';
import { Activity, RefreshCw } from 'lucide-react';

export default function InstitutionalSwing() {
  const [status, setStatus] = useState({});
  const [signals, setSignals] = useState([]);
  const [syncing, setSyncing] = useState(false);

  const loadData = async () => {
    try {
      const [stRes, sigRes] = await Promise.all([
        fetch('/api/institutional/status'),
        fetch('/api/institutional/signals?limit=30')
      ]);
      if (stRes.ok) setStatus(await stRes.json());
      if (sigRes.ok) {
        const d = await sigRes.json();
        setSignals(d.signals || []);
      }
    } catch (e) {
      console.error(e);
    }
  };

  useEffect(() => {
    loadData();
    const id = setInterval(loadData, 5000);
    return () => clearInterval(id);
  }, []);

  const syncEOD = async () => {
    setSyncing(true);
    try {
      await fetch('/api/institutional/eod-sync', { method: 'POST' });
      await loadData();
    } finally {
      setSyncing(false);
    }
  };

  const cardStyle = {
    background: '#14151A',
    border: '1px solid #262932',
    borderRadius: '10px',
    padding: '16px 20px'
  };

  return (
    <div style={{ padding: '20px', display: 'flex', flexDirection: 'column', gap: '20px', color: '#F3F4F6' }}>
      <div style={{ ...cardStyle, display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '16px' }}>
        <div>
          <h1 style={{ fontSize: '18px', fontWeight: 700, display: 'flex', alignItems: 'center', gap: '8px', margin: 0 }}>
            <Activity size={18} color="#FF5A1F" />
            Institutional Intelligence & Swing (MIS / CNC)
          </h1>
          <p style={{ fontSize: '12px', color: '#9CA3AF', marginTop: '4px' }}>
            NSE EOD Participant OI + Delivery %, BSE/NSE Corporate Filings, VPIN/CVD & Mode-3 Depth
          </p>
        </div>
        <button
          onClick={syncEOD}
          disabled={syncing}
          style={{
            padding: '8px 16px',
            borderRadius: '8px',
            background: '#FF5A1F',
            color: '#FFFFFF',
            border: 'none',
            fontSize: '12px',
            fontWeight: 600,
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            gap: '6px',
            opacity: syncing ? 0.6 : 1
          }}
        >
          <RefreshCw size={14} />
          {syncing ? 'Syncing NSE EOD...' : 'Sync NSE EOD'}
        </button>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '16px' }}>
        <div style={cardStyle}>
          <div style={{ fontSize: '12px', color: '#9CA3AF' }}>Engine Mode</div>
          <div style={{ fontSize: '18px', fontWeight: 700, color: '#00D09C', marginTop: '6px' }}>
            {status.mode || 'PAPER'} ({status.status || 'RUNNING'})
          </div>
        </div>
        <div style={cardStyle}>
          <div style={{ fontSize: '12px', color: '#9CA3AF' }}>Active Strategies</div>
          <div style={{ fontSize: '15px', fontWeight: 600, color: '#FFFFFF', marginTop: '6px' }}>
            MIS Equity + Swing CNC
          </div>
        </div>
        <div style={cardStyle}>
          <div style={{ fontSize: '12px', color: '#9CA3AF' }}>Footprint Events</div>
          <div style={{ fontSize: '18px', fontWeight: 700, color: '#FFFFFF', marginTop: '6px' }}>
            {status.footprint_events ?? 0}
          </div>
        </div>
        <div style={cardStyle}>
          <div style={{ fontSize: '12px', color: '#9CA3AF' }}>EOD OI / Filings</div>
          <div style={{ fontSize: '18px', fontWeight: 700, color: '#FFFFFF', marginTop: '6px' }}>
            {status.eod_participant_rows ?? 0} / {status.corporate_filings ?? 0}
          </div>
        </div>
      </div>

      <div style={{ ...cardStyle, padding: 0, overflow: 'hidden' }}>
        <div style={{ padding: '14px 20px', borderBottom: '1px solid #262932', fontSize: '13px', fontWeight: 600 }}>
          Institutional Footprint Signals
        </div>
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
            <thead style={{ background: '#1A1C23', color: '#9CA3AF', borderBottom: '1px solid #262932' }}>
              <tr>
                <th style={{ padding: '12px 16px' }}>Time (IST)</th>
                <th style={{ padding: '12px 16px' }}>Symbol</th>
                <th style={{ padding: '12px 16px' }}>Asset Class</th>
                <th style={{ padding: '12px 16px' }}>Regime</th>
                <th style={{ padding: '12px 16px' }}>Direction</th>
                <th style={{ padding: '12px 16px' }}>IFS Score</th>
                <th style={{ padding: '12px 16px' }}>AI Gate</th>
              </tr>
            </thead>
            <tbody>
              {signals.length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ padding: '28px 16px', textAlign: 'center', color: '#6B7280' }}>
                    No institutional footprint signals recorded yet. Click "Sync NSE EOD" or wait for market hours.
                  </td>
                </tr>
              ) : (
                signals.map((s, idx) => (
                  <tr key={s.event_id || idx} style={{ borderBottom: '1px solid #262932' }}>
                    <td style={{ padding: '12px 16px' }}>{s.timestamp_ist}</td>
                    <td style={{ padding: '12px 16px', fontWeight: 600 }}>{s.symbol}</td>
                    <td style={{ padding: '12px 16px' }}>{s.asset_class}</td>
                    <td style={{ padding: '12px 16px' }}>{s.regime}</td>
                    <td style={{ padding: '12px 16px' }}>
                      <span style={{
                        padding: '3px 8px',
                        borderRadius: '6px',
                        fontWeight: 600,
                        background: s.direction === 'BULLISH' ? 'rgba(0,208,156,0.15)' : 'rgba(239,68,68,0.15)',
                        color: s.direction === 'BULLISH' ? '#00D09C' : '#EF4444'
                      }}>
                        {s.direction}
                      </span>
                    </td>
                    <td style={{ padding: '12px 16px', fontWeight: 700 }}>{s.ifs_score}</td>
                    <td style={{ padding: '12px 16px' }}>{s.ai_decision || 'NOT_CALLED'}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
