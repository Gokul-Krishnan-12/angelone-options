import React, { useEffect, useState } from 'react';
import { BarChart3, RefreshCw, ShieldAlert, Activity, Layers } from 'lucide-react';
import { formatINR } from '../components/MetricsHud';

export default function IndexOptions({ state, onExitPosition }) {
  const [overview, setOverview] = useState(null);
  const [rsvcp, setRsvcp] = useState(null);
  const [loading, setLoading] = useState(true);

  const loadData = async () => {
    try {
      const [ovRes, rsRes] = await Promise.all([
        fetch('/api/overview/summary'),
        fetch('/api/stock-options/rs-vcp-oi/status?limit=30'),
      ]);
      if (ovRes.ok) setOverview(await ovRes.json());
      if (rsRes.ok) setRsvcp(await rsRes.json());
    } catch (e) {
      console.error('IndexOptions fetch error:', e);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
    const id = setInterval(loadData, 5000);
    return () => clearInterval(id);
  }, []);

  const idx = overview?.index_options || {};
  const shadow = idx.rs_vcp_shadow || rsvcp?.index_shadow || {};
  const spots = { ...(state?.spot_levels || {}), ...(idx.spot_levels || {}) };
  const futuresMap = shadow.futures_mapped || {};
  const statusByIdx = shadow.status_by_index || {};
  const openPos = idx.open_positions || [];
  const indexDecisions = (rsvcp?.recent || []).filter((d) => String(d.mode || '').startsWith('INDEX'));

  const indexNames = ['NIFTY', 'BANKNIFTY', 'SENSEX'];

  return (
    <div className="page-container" style={{ display: 'flex', flexDirection: 'column', gap: '1.1rem' }}>
      {/* Header */}
      <div className="hud-card" style={{ padding: '1rem 1.25rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem', flexWrap: 'wrap' }}>
            <BarChart3 size={18} color="#38bdf8" />
            <h2 style={{ fontSize: '1.18rem', fontWeight: 700, color: '#f8fafc', margin: 0 }}>
              Index Options Desk (NIFTY · BANKNIFTY · SENSEX)
            </h2>
            <span className="qt-badge qt-badge-cyan">RS-VCP-OI · INDEX_PAPER SHADOW</span>
            <span className="qt-badge qt-badge-amber">
              {idx.legacy_ilsme_active ? 'LEGACY ILSME ON' : 'LEGACY ILSME OFF'}
            </span>
          </div>
          <p className="qt-subtle" style={{ marginTop: '0.3rem' }}>
            Cash-settled index options using causal RS-VCP-OI (09:30–10:30 / 13:30–15:00 IST, 45m/30m hold, SEBI 0-DTE guard &lt;13:00 IST, real FUTIDX RVOL required).
          </p>
        </div>
        <button className="btn-secondary" onClick={loadData} style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.76rem' }}>
          <RefreshCw size={13} />
          <span>{loading ? 'Loading...' : 'Refresh'}</span>
        </button>
      </div>

      {/* Honest Validation Banner */}
      <div className="hud-card" style={{ padding: '0.8rem 1.1rem', borderLeft: '3px solid #f59e0b', display: 'flex', alignItems: 'center', gap: '0.65rem' }}>
        <ShieldAlert size={16} color="#f59e0b" />
        <div className="qt-subtle" style={{ color: '#fde68a' }}>
          <strong>Validation Status: INSUFFICIENT EVIDENCE — PAPER SHADOW ONLY.</strong>{' '}
          60d real 5m backtest (no RVOL available on Yahoo spot): Net +₹10,098 (IS +₹20,720 / OOS -₹10,622). Live FUTIDX volume &amp; option-chain quotes are being collected before enabling execution.
        </div>
      </div>

      {/* 3 Index Telemetry Cards */}
      <div className="qt-grid-4">
        {indexNames.map((name) => {
          const s = spots[name] || {};
          const spot = Number(s.spot || 0);
          const vwap = Number(s.vwap || 0);
          const diffPct = vwap > 0 ? ((spot - vwap) / vwap) * 100 : 0;
          const isAbove = spot >= vwap && vwap > 0;
          return (
            <div key={name} className="hud-card" style={{ padding: '1rem 1.15rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span style={{ fontWeight: 700, fontSize: '0.92rem', color: '#f8fafc' }}>{name}</span>
                <span className={`qt-badge ${isAbove ? 'qt-badge-emerald' : 'qt-badge-rose'}`}>
                  {vwap > 0 ? `${diffPct >= 0 ? '+' : ''}${diffPct.toFixed(2)}% vs VWAP` : 'NO VWAP'}
                </span>
              </div>
              <div className="qt-kpi-val" style={{ marginTop: '0.45rem' }}>
                ₹{spot.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
              </div>
              <div className="qt-subtle mono" style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.2rem', marginTop: '0.4rem' }}>
                <span>VWAP: {vwap ? vwap.toFixed(1) : '--'}</span>
                <span>PDH: {s.pdh ? Number(s.pdh).toFixed(1) : '--'}</span>
                <span>FUTIDX: {futuresMap[name] || 'Not mapped'}</span>
                <span>PDL: {s.pdl ? Number(s.pdl).toFixed(1) : '--'}</span>
              </div>
              <div style={{ marginTop: '0.6rem', paddingTop: '0.5rem', borderTop: '1px solid var(--border-light)', fontSize: '0.68rem' }}>
                <span className="text-muted">Shadow Bridge: </span>
                <span className="mono" style={{ color: '#7dd3fc' }}>
                  {statusByIdx[name] || 'INITIALIZING'}
                </span>
              </div>
            </div>
          );
        })}

        {/* Summary KPI Card */}
        <div className="hud-card" style={{ padding: '1rem 1.15rem' }}>
          <div className="qt-section-title"><Activity size={13} color="#38bdf8" /> Today&apos;s Index Summary</div>
          <div className="qt-kpi-val" style={{ color: (idx.paper_net_pnl || 0) >= 0 ? '#10b981' : '#f43f5e' }}>
            {(idx.paper_net_pnl || 0) >= 0 ? '+' : '-'}{formatINR(Math.abs(idx.paper_net_pnl || 0))}
          </div>
          <div className="qt-subtle mono" style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem', marginTop: '0.35rem' }}>
            <span>Paper Trades: {idx.paper_trades_today ?? 0} ({idx.paper_status || 'IDLE'})</span>
            <span>Live Trades: {idx.live_trades_today ?? 0} ({idx.real_status || 'PAUSED'})</span>
            <span>Bridge Evals / Signals: {shadow.eval_count ?? 0} / {shadow.signal_count ?? 0}</span>
          </div>
        </div>
      </div>

      {/* Open Index Positions */}
      <div className="hud-card" style={{ padding: '1rem 1.2rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.7rem' }}>
          <div className="qt-section-title"><Layers size={14} color="#10b981" /> Open Index Positions ({openPos.length})</div>
          <span className="qt-badge qt-badge-cyan">Mode: {idx.execution_mode || 'PAPER'}</span>
        </div>
        {openPos.length === 0 ? (
          <div className="qt-subtle" style={{ padding: '1rem 0', textAlign: 'center' }}>
            No open index option positions. Shadow bridge is monitoring live NIFTY, BANKNIFTY &amp; SENSEX 3m bars + FUTIDX volume.
          </div>
        ) : (
          <div className="table-wrapper">
            <table className="fintech-table">
              <thead>
                <tr><th>Contract</th><th>Mode</th><th>Qty</th><th>Entry</th><th>LTP</th><th>SL / T1</th><th>Unrealized</th><th>Action</th></tr>
              </thead>
              <tbody>
                {openPos.map((p) => {
                  const upnl = Number(p.unrealized_pnl || 0);
                  return (
                    <tr key={p.symbol}>
                      <td className="mono font-semibold" style={{ color: '#fff' }}>{p.symbol}</td>
                      <td><span className={`qt-badge ${p.is_paper ? 'qt-badge-cyan' : 'qt-badge-rose'}`}>{p.is_paper ? 'PAPER' : 'LIVE'}</span></td>
                      <td className="mono">{p.quantity}</td>
                      <td className="mono">₹{Number(p.entry_price || 0).toFixed(2)}</td>
                      <td className="mono">₹{Number(p.current_ltp || 0).toFixed(2)}</td>
                      <td className="mono">₹{Number(p.stop_loss || 0).toFixed(2)} / ₹{Number(p.target_1 || 0).toFixed(2)}</td>
                      <td className={`mono ${upnl >= 0 ? 'profit-text' : 'loss-text'}`}>{upnl >= 0 ? '+' : '-'}{formatINR(Math.abs(upnl))}</td>
                      <td>
                        <button className="btn-secondary" style={{ fontSize: '0.7rem', padding: '0.2rem 0.55rem' }} onClick={() => onExitPosition?.(p.symbol)}>
                          Exit
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* RS-VCP-OI Index Shadow Decisions */}
      <div className="hud-card" style={{ padding: '1rem 1.2rem' }}>
        <div className="qt-section-title" style={{ marginBottom: '0.7rem' }}>
          RS-VCP-OI Index Shadow Decisions ({indexDecisions.length})
        </div>
        {indexDecisions.length === 0 ? (
          <div className="qt-subtle" style={{ padding: '0.9rem 0', textAlign: 'center' }}>
            No INDEX_PAPER shadow decisions logged yet. Waiting for multi-day FUTIDX volume baseline &amp; live option depth quotes.
          </div>
        ) : (
          <div className="table-wrapper">
            <table className="fintech-table">
              <thead>
                <tr><th>Timestamp</th><th>Symbol</th><th>Spread %</th><th>DTE</th><th>R/Friction</th><th>Decision</th><th>Reasons</th></tr>
              </thead>
              <tbody>
                {indexDecisions.map((d) => (
                  <tr key={d.id}>
                    <td className="mono qt-subtle">{String(d.timestamp || '').slice(0, 19).replace('T', ' ')}</td>
                    <td className="mono" style={{ color: '#fff' }}>{d.symbol}</td>
                    <td className="mono">{Number(d.spread_pct || 0).toFixed(2)}%</td>
                    <td className="mono">{d.dte_days ?? '--'}</td>
                    <td className="mono">{Number(d.reward_to_friction || 0).toFixed(2)}x</td>
                    <td><span className={`qt-badge ${d.decision === 'APPROVED' ? 'qt-badge-emerald' : 'qt-badge-rose'}`}>{d.decision}</span></td>
                    <td className="qt-subtle">{(d.reasons || []).join('; ') || 'Passed all gates'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
