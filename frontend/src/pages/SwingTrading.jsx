import React, { useEffect, useState } from 'react';
import {
  TrendingUp,
  RefreshCw,
  ShieldCheck,
  Zap,
  Sliders,
  ChevronDown,
  ChevronUp,
  Clock,
  AlertTriangle,
} from 'lucide-react';
import { formatINR } from '../components/MetricsHud';

const fmtPct = (v, signed = false) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return 'N/A';
  const n = Number(v);
  return `${signed && n > 0 ? '+' : ''}${n.toFixed(1)}%`;
};

const fmtNum = (v) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return 'N/A';
  return Number(v).toLocaleString('en-IN', { maximumFractionDigits: 1 });
};

export default function SwingTrading() {
  const [status, setStatus] = useState(null);
  const [signals, setSignals] = useState([]);
  const [scans, setScans] = useState([]);
  const [positions, setPositions] = useState([]);
  const [orders, setOrders] = useState([]);
  const [tab, setTab] = useState('signals');
  const [expandedKey, setExpandedKey] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [draft, setDraft] = useState(null);
  const [notice, setNotice] = useState('');

  const loadAll = async () => {
    try {
      const [stR, sigR, scR, posR, ordR] = await Promise.all([
        fetch('/api/swing/status'),
        fetch('/api/swing/signals?limit=40'),
        fetch('/api/swing/scans?limit=20'),
        fetch('/api/swing/positions'),
        fetch('/api/swing/orders?limit=30'),
      ]);
      if (stR.ok) {
        const st = await stR.json();
        setStatus(st);
        if (!draft && st.settings) setDraft({ ...st.settings });
      }
      if (sigR.ok) setSignals((await sigR.json()).signals || []);
      if (scR.ok) setScans((await scR.json()).scans || []);
      if (posR.ok) setPositions((await posR.json()).positions || []);
      if (ordR.ok) setOrders((await ordR.json()).orders || []);
    } catch (e) {
      console.error('Swing load err:', e);
    }
  };

  useEffect(() => {
    loadAll();
    const id = setInterval(loadAll, 15000);
    return () => clearInterval(id);
  }, []);

  const runScanNow = async () => {
    setScanning(true);
    setNotice('Running NSE equity daily technical + Screener financials + AI swing scan...');
    try {
      const res = await fetch('/api/swing/scan', { method: 'POST' });
      const data = await res.json();
      if (data.status === 'success') {
        const s = data.scan || {};
        setNotice(`Scan done: ${s.evaluated_count} stocks evaluated · ${s.passed_technical} passed technicals · ${s.signals_count} setups (${s.alerts_sent} Telegram alert(s), ${s.live_orders_placed} live order(s)).`);
      } else {
        setNotice(data.message || data.detail || 'Scan finished with notice.');
      }
      await loadAll();
    } catch (e) {
      setNotice('Swing scan failed: ' + e.message);
    } finally {
      setScanning(false);
    }
  };

  const toggleLiveMode = async () => {
    const currentlyLive = Boolean(status?.live_setting_enabled);
    const nextLive = !currentlyLive;
    if (nextLive) {
      if (!window.confirm('Enable LIVE NSE Equity CNC Delivery execution? Real BUY orders will be placed on Angel One when risk gates pass.')) {
        return;
      }
    }
    const res = await fetch('/api/swing/mode', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ live_enabled: nextLive, confirm_live: nextLive }),
    });
    const d = await res.json();
    if (!res.ok) {
      setNotice(`Cannot enable LIVE: ${d.detail || d.message}`);
    } else {
      setNotice(d.live_allowed ? 'Swing LIVE CNC mode enabled.' : `Swing mode updated: ${d.mode} (${d.live_block_reason || 'Alerts Only'}).`);
    }
    await loadAll();
  };

  const saveSettings = async () => {
    if (!draft) return;
    const payload = {
      capital: Number(draft.capital),
      risk_per_trade_pct: Number(draft.risk_per_trade_pct),
      max_open_positions: parseInt(draft.max_open_positions, 10),
      max_position_pct: Number(draft.max_position_pct),
      max_sector_positions: parseInt(draft.max_sector_positions, 10),
      max_portfolio_heat_pct: Number(draft.max_portfolio_heat_pct),
      min_rr: Number(draft.min_rr),
      min_composite_score: Number(draft.min_composite_score),
      max_signals_per_scan: parseInt(draft.max_signals_per_scan, 10),
      scan_time_eod: String(draft.scan_time_eod || '16:15'),
      scan_time_morning: String(draft.scan_time_morning || '09:20'),
      enable_morning_check: Boolean(draft.enable_morning_check),
      enable_ai: Boolean(draft.enable_ai),
      send_telegram_alerts: Boolean(draft.send_telegram_alerts),
    };
    const res = await fetch('/api/swing/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      setNotice('Swing risk & schedule settings saved.');
      setShowSettings(false);
      await loadAll();
    } else {
      const d = await res.json().catch(() => ({}));
      setNotice('Settings error: ' + (d.detail || res.status));
    }
  };

  const cfg = status?.settings || {};
  const isLive = status?.mode === 'LIVE';
  const lastScan = status?.last_scan;

  return (
    <div className="page-container" style={{ display: 'flex', flexDirection: 'column', gap: '1.1rem' }}>
      {/* Header */}
      <div className="hud-card" style={{ padding: '1.05rem 1.25rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.85rem' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem', flexWrap: 'wrap' }}>
            <TrendingUp size={19} color="#818cf8" />
            <h2 style={{ fontSize: '1.2rem', fontWeight: 700, color: '#f8fafc', margin: 0 }}>
              Swing Trading Desk (NSE Equity CNC)
            </h2>
            <span className={`qt-badge ${isLive ? 'qt-badge-rose' : 'qt-badge-emerald'}`}>
              {isLive ? 'LIVE CNC EXECUTION' : 'PAPER — TELEGRAM ALERTS ONLY'}
            </span>
          </div>
          <p className="qt-subtle" style={{ marginTop: '0.3rem' }}>
            Weinstein Stage-2 + Minervini VCP / EMA Pullback + Screener.in Financials &amp; Quarterly Results + AI Thesis · Independent Risk &amp; Sizing.
          </p>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem', flexWrap: 'wrap' }}>
          <button className="btn-secondary" onClick={() => setShowSettings((v) => !v)} style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', fontSize: '0.76rem' }}>
            <Sliders size={13} />
            <span>Swing Risk &amp; Schedule</span>
          </button>
          <button
            className="btn-secondary"
            onClick={toggleLiveMode}
            style={{
              display: 'flex', alignItems: 'center', gap: '0.35rem', fontSize: '0.76rem',
              borderColor: isLive ? 'rgba(244,63,94,0.5)' : 'rgba(16,185,129,0.4)',
              color: isLive ? '#fda4af' : '#34d399',
            }}
          >
            {isLive ? <Zap size={13} /> : <ShieldCheck size={13} />}
            <span>{isLive ? 'Switch to Paper Alerts' : 'Enable Live CNC'}</span>
          </button>
          <button
            className="btn-primary"
            onClick={runScanNow}
            disabled={scanning || status?.is_scanning}
            style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.78rem', background: 'linear-gradient(135deg,#0ea5e9,#6366f1)', border: 'none' }}
          >
            <RefreshCw size={13} style={{ animation: scanning ? 'spin 1s linear infinite' : 'none' }} />
            <span>{scanning ? 'Scanning NSE...' : 'Run Swing Scan Now'}</span>
          </button>
        </div>
      </div>

      {/* Mode / Schedule Info Notice */}
      <div className="hud-card" style={{ padding: '0.75rem 1.1rem', borderLeft: `3px solid ${isLive ? '#f43f5e' : '#10b981'}`, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
        <div className="qt-subtle" style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: '#e2e8f0' }}>
          <Clock size={14} color="#38bdf8" />
          <span>
            <strong>Scheduled Non-Intraday Run:</strong> Runs once post-market at <code className="mono">{status?.schedule_eod_ist || '16:15'} IST</code>
            {status?.enable_morning_check ? <> &amp; morning check at <code className="mono">{status?.schedule_morning_ist || '09:20'} IST</code></> : null}{' '}
            (NSE trading days only — does not run continuously during market hours).
          </span>
        </div>
        {!status?.live_orders_env_unlocked && (
          <span className="qt-badge qt-badge-amber">
            <AlertTriangle size={11} /> LIVE LOCKED (env)
          </span>
        )}
      </div>

      {notice && (
        <div className="hud-card" style={{ padding: '0.65rem 1rem', borderColor: 'var(--border-accent)', fontSize: '0.76rem', color: '#7dd3fc' }}>
          {notice}
        </div>
      )}

      {/* KPI Cards */}
      <div className="qt-grid-4">
        <div className="hud-card" style={{ padding: '0.95rem 1.15rem' }}>
          <div className="qt-section-title">Swing Capital Allocation</div>
          <div className="qt-kpi-val">{formatINR(cfg.capital || 200000)}</div>
          <div className="qt-subtle mono">Risk/Trade: {cfg.risk_per_trade_pct ?? 1.0}% · Max Pos: {cfg.max_position_pct ?? 25}%</div>
        </div>
        <div className="hud-card" style={{ padding: '0.95rem 1.15rem' }}>
          <div className="qt-section-title">Portfolio Heat / Slots</div>
          <div className="qt-kpi-val">{status?.open_positions_count ?? 0} / {cfg.max_open_positions ?? 5}</div>
          <div className="qt-subtle mono">Open Risk: {formatINR(status?.total_heat_amount || 0)} · Cap: {cfg.max_portfolio_heat_pct ?? 5}%</div>
        </div>
        <div className="hud-card" style={{ padding: '0.95rem 1.15rem' }}>
          <div className="qt-section-title">Latest Macro Regime</div>
          <div className="qt-kpi-val" style={{ fontSize: '1.1rem', color: lastScan?.market_regime === 'RISK_ON' ? '#10b981' : (lastScan?.market_regime === 'RISK_OFF' ? '#f43f5e' : '#f59e0b') }}>
            {lastScan?.market_regime || 'NOT SCANNED YET'}
          </div>
          <div className="qt-subtle">{lastScan?.nifty_summary || 'Click "Run Swing Scan Now" or wait for 16:15 IST'}</div>
        </div>
        <div className="hud-card" style={{ padding: '0.95rem 1.15rem' }}>
          <div className="qt-section-title">Saved Swing Signals</div>
          <div className="qt-kpi-val">{signals.length}</div>
          <div className="qt-subtle mono">Min R:R 1:{cfg.min_rr ?? 2.0} · Telegram: {cfg.send_telegram_alerts ? 'ON' : 'OFF'}</div>
        </div>
      </div>

      {/* Collapsible Settings Drawer */}
      {showSettings && draft && (
        <div className="hud-card" style={{ padding: '1.1rem 1.25rem', borderColor: 'rgba(129,140,248,0.4)' }}>
          <div className="qt-section-title" style={{ marginBottom: '0.8rem' }}>
            <Sliders size={14} color="#818cf8" /> Independent Swing Risk, Position Sizing &amp; Schedule
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '0.75rem' }}>
            {[
              ['capital', 'Swing Capital (₹)', 'number'],
              ['risk_per_trade_pct', 'Risk / Trade (%)', 'number'],
              ['max_open_positions', 'Max Open Positions', 'number'],
              ['max_position_pct', 'Max Position Size (%)', 'number'],
              ['max_sector_positions', 'Max / Sector', 'number'],
              ['max_portfolio_heat_pct', 'Max Portfolio Heat (%)', 'number'],
              ['min_rr', 'Minimum R:R', 'number'],
              ['min_composite_score', 'Min Score (0-100)', 'number'],
              ['max_signals_per_scan', 'Max Signals / Scan', 'number'],
              ['scan_time_eod', 'EOD Scan (IST HH:MM)', 'text'],
              ['scan_time_morning', 'Morning Check (IST)', 'text'],
            ].map(([k, label, type]) => (
              <label key={k} style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem', fontSize: '0.72rem', color: 'var(--text-muted)' }}>
                <span>{label}</span>
                <input
                  className="qt-input"
                  type={type}
                  step={type === 'number' ? 'any' : undefined}
                  value={draft[k] ?? ''}
                  onChange={(e) => setDraft((p) => ({ ...p, [k]: e.target.value }))}
                />
              </label>
            ))}
          </div>
          <div style={{ display: 'flex', gap: '1.2rem', flexWrap: 'wrap', marginTop: '0.85rem', fontSize: '0.76rem' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer' }}>
              <input type="checkbox" checked={Boolean(draft.enable_ai)} onChange={(e) => setDraft((p) => ({ ...p, enable_ai: e.target.checked }))} />
              <span>Enable Gemini AI Thesis Review</span>
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer' }}>
              <input type="checkbox" checked={Boolean(draft.send_telegram_alerts)} onChange={(e) => setDraft((p) => ({ ...p, send_telegram_alerts: e.target.checked }))} />
              <span>Send Telegram Alerts</span>
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer' }}>
              <input type="checkbox" checked={Boolean(draft.enable_morning_check)} onChange={(e) => setDraft((p) => ({ ...p, enable_morning_check: e.target.checked }))} />
              <span>Enable Optional Morning Check</span>
            </label>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.6rem', marginTop: '0.9rem' }}>
            <button className="btn-secondary" onClick={() => setShowSettings(false)}>Cancel</button>
            <button className="btn-primary" onClick={saveSettings}>Save Swing Settings</button>
          </div>
        </div>
      )}

      {/* Tabs */}
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
        {[
          ['signals', `Screened Signals (${signals.length})`],
          ['positions', `Live CNC Positions (${positions.length})`],
          ['orders', `Live CNC Orders (${orders.length})`],
          ['scans', `Scan History (${scans.length})`],
        ].map(([k, lbl]) => (
          <button
            key={k}
            className="btn-secondary"
            onClick={() => setTab(k)}
            style={{
              fontSize: '0.76rem',
              background: tab === k ? 'rgba(56,189,248,0.16)' : 'var(--bg-dark-card)',
              borderColor: tab === k ? 'var(--accent-blue)' : 'var(--border-light)',
              color: tab === k ? '#7dd3fc' : 'var(--text-muted)',
            }}
          >
            {lbl}
          </button>
        ))}
      </div>

      {/* Signals View */}
      {tab === 'signals' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
          {signals.length === 0 ? (
            <div className="hud-card" style={{ padding: '2rem', textAlign: 'center', color: 'var(--text-muted)', fontSize: '0.82rem' }}>
              No swing setups recorded yet. Click <strong>Run Swing Scan Now</strong> to screen NSE equities for fundamentals, quarterly results, Stage-2 technicals, and AI conviction.
            </div>
          ) : (
            signals.map((s) => {
              const isOpen = expandedKey === s.signal_key;
              const fin = s.financials || {};
              const qres = s.results || {};
              const tech = s.technicals || {};
              const ai = s.ai || {};
              return (
                <div key={s.signal_key} className="hud-card" style={{ padding: '0.95rem 1.15rem' }}>
                  <div
                    style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.65rem', cursor: 'pointer' }}
                    onClick={() => setExpandedKey(isOpen ? null : s.signal_key)}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
                      <strong className="mono" style={{ fontSize: '0.98rem', color: '#f8fafc' }}>{s.symbol}</strong>
                      <span className="qt-badge qt-badge-indigo">{s.setup_type}</span>
                      <span className="qt-badge qt-badge-cyan">{s.sector}</span>
                      <span className={`qt-badge ${s.mode === 'LIVE' ? 'qt-badge-rose' : 'qt-badge-emerald'}`}>
                        {s.status || s.mode}
                      </span>
                      {ai.decision && ai.decision !== 'UNAVAILABLE' && (
                        <span className={`qt-badge ${ai.decision === 'APPROVE' ? 'qt-badge-emerald' : (ai.decision === 'AVOID' ? 'qt-badge-rose' : 'qt-badge-amber')}`}>
                          AI: {ai.decision}{ai.conviction_score != null ? ` ${ai.conviction_score}` : ''}
                        </span>
                      )}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', fontSize: '0.78rem' }} className="mono">
                      <span>Buy <strong style={{ color: '#34d399' }}>₹{Number(s.buy_price).toFixed(2)}</strong></span>
                      <span>SL <strong style={{ color: '#fb7185' }}>₹{Number(s.stop_loss).toFixed(2)}</strong> ({fmtPct(-s.stop_loss_pct)})</span>
                      <span>T1 <strong style={{ color: '#7dd3fc' }}>₹{Number(s.target_1).toFixed(2)}</strong></span>
                      <span>R:R <strong>1:{Number(s.rr_ratio).toFixed(2)}</strong></span>
                      <span>Score <strong>{Number(s.composite_score).toFixed(1)}</strong></span>
                      {isOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
                    </div>
                  </div>

                  {isOpen && (
                    <div style={{ marginTop: '0.9rem', paddingTop: '0.9rem', borderTop: '1px solid var(--border-light)', display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '0.85rem', fontSize: '0.74rem' }}>
                      <div style={{ background: 'var(--bg-dark)', padding: '0.7rem', borderRadius: '8px', border: '1px solid var(--border-light)' }}>
                        <div className="qt-section-title" style={{ marginBottom: '0.35rem' }}>Trade Plan &amp; Sizing</div>
                        <div className="mono" style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
                          <span>Zone: ₹{Number(s.buy_zone_low).toFixed(2)} – ₹{Number(s.buy_zone_high).toFixed(2)}</span>
                          <span>Target 2: ₹{Number(s.target_2).toFixed(2)}</span>
                          <span>Qty: {s.qty} shares ({formatINR(s.position_value)})</span>
                          <span>Max Risk: {formatINR(s.risk_amount)}</span>
                          <span>Est CNC Charges: {formatINR(s.delivery_cost_est)}</span>
                          <span>Signal Date: {s.signal_date} · TG: {s.telegram_sent ? 'Sent' : 'No'}</span>
                        </div>
                      </div>
                      <div style={{ background: 'var(--bg-dark)', padding: '0.7rem', borderRadius: '8px', border: '1px solid var(--border-light)' }}>
                        <div className="qt-section-title" style={{ marginBottom: '0.35rem' }}>Financials ({s.fundamental_status})</div>
                        <div className="mono" style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
                          <span>Mkt Cap: {fin.market_cap_cr ? `₹${fmtNum(fin.market_cap_cr)} Cr` : 'N/A'}</span>
                          <span>P/E: {fmtNum(fin.pe_ratio)} | ROCE: {fmtPct(fin.roce_pct)}</span>
                          <span>ROE: {fmtPct(fin.roe_pct)} | D/E: {fmtNum(fin.debt_to_equity)}</span>
                          <span>Fund Score: {s.fundamental_score}/100</span>
                        </div>
                      </div>
                      <div style={{ background: 'var(--bg-dark)', padding: '0.7rem', borderRadius: '8px', border: '1px solid var(--border-light)' }}>
                        <div className="qt-section-title" style={{ marginBottom: '0.35rem' }}>Results ({qres.latest_quarter || 'Latest'})</div>
                        <div className="mono" style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
                          <span>Sales YoY: {fmtPct(qres.sales_yoy_pct, true)} | QoQ: {fmtPct(qres.sales_qoq_pct, true)}</span>
                          <span>Profit YoY: {fmtPct(qres.profit_yoy_pct, true)} | QoQ: {fmtPct(qres.profit_qoq_pct, true)}</span>
                          <span>OPM: {fmtPct(qres.opm_pct)} | EPS: {fmtNum(qres.eps)}</span>
                          <span>Earnings Risk: {s.earnings_risk}</span>
                        </div>
                      </div>
                      <div style={{ background: 'var(--bg-dark)', padding: '0.7rem', borderRadius: '8px', border: '1px solid var(--border-light)' }}>
                        <div className="qt-section-title" style={{ marginBottom: '0.35rem' }}>Technicals &amp; AI Thesis</div>
                        <div className="mono" style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
                          <span>RSI14: {fmtNum(tech.rsi_14)} | Vol/50d: {fmtNum(tech.vol_ratio_50d)}x</span>
                          <span>RS3m vs NIFTY: {fmtPct(tech.rs_3m_vs_nifty_pct, true)}</span>
                          <span>52W High Dist: {fmtPct(tech.dist_52w_high_pct, true)}</span>
                          <span>VCP Ratio: {fmtNum(tech.vcp_ratio)} | Avg ₹{fmtNum(tech.avg_traded_val_cr)} Cr</span>
                        </div>
                        {ai.thesis && <div style={{ marginTop: '0.45rem', color: '#cbd5e1', fontStyle: 'italic' }}>{ai.thesis}</div>}
                      </div>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}

      {tab === 'positions' && (
        <div className="hud-card" style={{ padding: '1rem 1.2rem' }}>
          {positions.length === 0 ? (
            <div className="qt-subtle" style={{ textAlign: 'center', padding: '1.5rem' }}>No live CNC swing positions open. (In PAPER mode, alerts are sent to Telegram without placing trades.)</div>
          ) : (
            <div className="table-wrapper">
              <table className="fintech-table">
                <thead><tr><th>Symbol</th><th>Sector</th><th>Qty</th><th>Entry</th><th>SL</th><th>Target 1 / 2</th><th>Risk ₹</th><th>Order ID</th></tr></thead>
                <tbody>
                  {positions.map((p) => (
                    <tr key={p.symbol}>
                      <td className="mono" style={{ color: '#fff', fontWeight: 700 }}>{p.symbol}</td>
                      <td>{p.sector}</td>
                      <td className="mono">{p.qty}</td>
                      <td className="mono">₹{Number(p.entry_price).toFixed(2)}</td>
                      <td className="mono" style={{ color: '#fb7185' }}>₹{Number(p.stop_loss).toFixed(2)}</td>
                      <td className="mono">₹{Number(p.target_1).toFixed(2)} / ₹{Number(p.target_2).toFixed(2)}</td>
                      <td className="mono">{formatINR(p.risk_amount)}</td>
                      <td className="mono qt-subtle">{p.order_id}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === 'orders' && (
        <div className="hud-card" style={{ padding: '1rem 1.2rem' }}>
          {orders.length === 0 ? (
            <div className="qt-subtle" style={{ textAlign: 'center', padding: '1.5rem' }}>No live CNC swing orders submitted yet.</div>
          ) : (
            <div className="table-wrapper">
              <table className="fintech-table">
                <thead><tr><th>Time</th><th>Order ID</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Price</th><th>Product</th><th>Status</th></tr></thead>
                <tbody>
                  {orders.map((o) => (
                    <tr key={o.order_id}>
                      <td className="mono qt-subtle">{String(o.created_at || '').slice(0, 19).replace('T', ' ')}</td>
                      <td className="mono">{o.order_id}</td>
                      <td className="mono" style={{ color: '#fff' }}>{o.symbol}</td>
                      <td><span className="qt-badge qt-badge-emerald">{o.transaction_type}</span></td>
                      <td className="mono">{o.qty}</td>
                      <td className="mono">₹{Number(o.price).toFixed(2)}</td>
                      <td className="mono">{o.product_type}</td>
                      <td>{o.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === 'scans' && (
        <div className="hud-card" style={{ padding: '1rem 1.2rem' }}>
          {scans.length === 0 ? (
            <div className="qt-subtle" style={{ textAlign: 'center', padding: '1.5rem' }}>No swing scan runs logged yet.</div>
          ) : (
            <div className="table-wrapper">
              <table className="fintech-table">
                <thead><tr><th>Timestamp</th><th>Trigger</th><th>Regime</th><th>Evaluated</th><th>Tech Hits</th><th>Signals</th><th>TG Alerts</th><th>Live Orders</th><th>Notes</th></tr></thead>
                <tbody>
                  {scans.map((r) => (
                    <tr key={r.scan_id}>
                      <td className="mono qt-subtle">{String(r.created_at || '').slice(0, 19).replace('T', ' ')}</td>
                      <td><span className="qt-badge qt-badge-cyan">{r.trigger_type}</span></td>
                      <td><span className={`qt-badge ${r.market_regime === 'RISK_ON' ? 'qt-badge-emerald' : (r.market_regime === 'RISK_OFF' ? 'qt-badge-rose' : 'qt-badge-amber')}`}>{r.market_regime}</span></td>
                      <td className="mono">{r.evaluated_count}</td>
                      <td className="mono">{r.passed_technical}</td>
                      <td className="mono">{r.signals_count}</td>
                      <td className="mono">{r.alerts_sent}</td>
                      <td className="mono">{r.live_orders_placed}</td>
                      <td className="qt-subtle">{r.notes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
