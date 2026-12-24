import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  BarChart3,
  ShieldCheck,
  Zap,
  TrendingUp,
  ArrowUpRight,
  Wallet,
  Activity,
  Database,
  RefreshCw,
} from 'lucide-react';
import MarketRadar from '../components/MarketRadar';
import PositionsTable from '../components/PositionsTable';
import { formatINR } from '../components/MetricsHud';

export default function Dashboard({
  state,
  isConfigured,
  onOpenConnectModal,
  onExitPosition,
}) {
  const [overview, setOverview] = useState(null);
  const [loadingOv, setLoadingOv] = useState(true);

  const loadOverview = async () => {
    try {
      const res = await fetch('/api/overview/summary');
      if (res.ok) setOverview(await res.json());
    } catch (e) {
      console.error('Overview fetch err:', e);
    } finally {
      setLoadingOv(false);
    }
  };

  useEffect(() => {
    loadOverview();
    const id = setInterval(loadOverview, 5000);
    return () => clearInterval(id);
  }, []);

  const rms = state.broker_rms || {};
  const isLiveSynced = Boolean(rms.is_live_synced);
  const liveCash = Number(rms.availablecash || 0);
  const liveNet = Number(rms.net || 0);

  const idx = overview?.index_options || {};
  const so = overview?.stock_options || {};
  const sw = overview?.swing_trading || {};
  const soPaperSum = so.paper_summary || {};
  const soLiveSum = so.live_summary || {};
  const rsvcpCounts = so.rsvcp_counts || {};
  const shadow = idx.rs_vcp_shadow || {};
  const positions = state.positions || [];

  const fmtSigned = (v) => {
    const n = Number(v || 0);
    return `${n >= 0 ? '+' : '-'}${formatINR(Math.abs(n))}`;
  };

  return (
    <div className="page-container" style={{ display: 'flex', flexDirection: 'column', gap: '1.1rem' }}>
      {/* Unified Header */}
      <div className="hud-card" style={{ padding: '1rem 1.25rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.8rem' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.55rem', flexWrap: 'wrap' }}>
            <span className="pulse-dot" style={{ background: isLiveSynced ? '#10b981' : '#f59e0b' }} />
            <h2 style={{ fontSize: '1.22rem', fontWeight: 700, color: '#f8fafc', margin: 0 }}>
              QuantDesk Command Center
            </h2>
            <span className={`qt-badge ${state.execution_mode === 'LIVE' ? 'qt-badge-rose' : 'qt-badge-emerald'}`}>
              {state.execution_mode || 'PAPER'} MODE
            </span>
            <span className={`qt-badge ${isLiveSynced ? 'qt-badge-cyan' : 'qt-badge-amber'}`}>
              {isLiveSynced ? 'ANGEL ONE RMS LIVE' : 'BROKER OFFLINE'}
            </span>
          </div>
          <div className="qt-subtle" style={{ marginTop: '0.25rem' }}>
            Unified real telemetry across Index Options, Stock Options (Paper &amp; Live), RS-VCP-OI gates, and Swing Equity (CNC).
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
          <div className="balance-chip" style={{ cursor: 'default' }}>
            <Wallet size={13} color="#38bdf8" />
            <span className="mono" style={{ fontSize: '0.76rem', color: '#f8fafc' }}>
              RMS: {formatINR(liveNet)} · Cash: {formatINR(liveCash)}
            </span>
          </div>
          {!isConfigured ? (
            <button className="btn-primary" onClick={onOpenConnectModal} style={{ fontSize: '0.75rem' }}>
              Connect Broker
            </button>
          ) : (
            <button className="btn-secondary" onClick={loadOverview} style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', fontSize: '0.74rem' }}>
              <RefreshCw size={12} />
              <span>{loadingOv ? '...' : 'Refresh'}</span>
            </button>
          )}
        </div>
      </div>

      {/* 4-Domain Portfolio Strip */}
      <div className="qt-grid-4">
        <Link to="/index-options" style={{ textDecoration: 'none' }} className="hud-card" >
          <div style={{ padding: '1rem 1.15rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="qt-section-title"><BarChart3 size={13} color="#38bdf8" /> Index Options</span>
              <ArrowUpRight size={14} color="#64748b" />
            </div>
            <div className="qt-kpi-val" style={{ color: (idx.paper_net_pnl || 0) >= 0 ? '#10b981' : '#f43f5e' }}>
              {fmtSigned(idx.paper_net_pnl || 0)}
            </div>
            <div className="qt-subtle mono">
              Today: {idx.paper_trades_today ?? 0}P / {idx.live_trades_today ?? 0}L · Open: {(idx.open_positions || []).length}
            </div>
            <div className="qt-subtle mono" style={{ marginTop: '0.25rem', color: '#7dd3fc' }}>
              Shadow Evals: {shadow.eval_count ?? 0} · Signals: {shadow.signal_count ?? 0}
            </div>
          </div>
        </Link>

        <Link to="/stock-options-paper-trading" style={{ textDecoration: 'none' }} className="hud-card">
          <div style={{ padding: '1rem 1.15rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="qt-section-title"><ShieldCheck size={13} color="#10b981" /> Stock Opt (Paper)</span>
              <ArrowUpRight size={14} color="#64748b" />
            </div>
            <div className="qt-kpi-val" style={{ color: (soPaperSum.total_net_pnl || 0) >= 0 ? '#10b981' : '#f43f5e' }}>
              {fmtSigned(soPaperSum.total_net_pnl || 0)}
            </div>
            <div className="qt-subtle mono">
              Trades: {soPaperSum.total_trades ?? 0} · WR: {soPaperSum.win_rate_pct ?? 0}% · PF: {soPaperSum.profit_factor ?? '--'}
            </div>
            <div className="qt-subtle mono" style={{ marginTop: '0.25rem', color: '#94a3b8' }}>
              Open: {(so.open_paper || []).length} · Scans today: {so.scans_today ?? 0}
            </div>
          </div>
        </Link>

        <Link to="/stock-options-trading" style={{ textDecoration: 'none' }} className="hud-card">
          <div style={{ padding: '1rem 1.15rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="qt-section-title"><Zap size={13} color="#f59e0b" /> Stock Opt (Live)</span>
              <ArrowUpRight size={14} color="#64748b" />
            </div>
            <div className="qt-kpi-val" style={{ color: (soLiveSum.total_net_pnl || 0) >= 0 ? '#10b981' : '#f43f5e' }}>
              {fmtSigned(soLiveSum.total_net_pnl || 0)}
            </div>
            <div className="qt-subtle mono">
              Trades: {soLiveSum.total_trades ?? 0} · WR: {soLiveSum.win_rate_pct ?? 0}% · Open: {(so.open_live || []).length}
            </div>
            <div className="qt-subtle mono" style={{ marginTop: '0.25rem', color: '#fcd34d' }}>
              Safety Gate: RS-VCP-OI ENFORCED
            </div>
          </div>
        </Link>

        <Link to="/swing-trading" style={{ textDecoration: 'none' }} className="hud-card">
          <div style={{ padding: '1rem 1.15rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="qt-section-title"><TrendingUp size={13} color="#818cf8" /> Swing Trading (CNC)</span>
              <ArrowUpRight size={14} color="#64748b" />
            </div>
            <div className="qt-kpi-val" style={{ fontSize: '1.1rem', color: sw.mode === 'LIVE' ? '#fb7185' : '#34d399' }}>
              {sw.mode === 'LIVE' ? 'LIVE CNC' : 'PAPER ALERTS'}
            </div>
            <div className="qt-subtle mono">
              Signals: {sw.signals_count ?? 0} · Open: {sw.open_positions ?? 0}
            </div>
            <div className="qt-subtle mono" style={{ marginTop: '0.25rem', color: '#a5b4fc' }}>
              EOD Schedule: {sw.schedule_eod_ist || '16:15'} IST · {sw.last_scan?.market_regime || 'IDLE'}
            </div>
          </div>
        </Link>
      </div>

      {/* Live Index Spot Radar */}
      <MarketRadar spotLevels={idx.spot_levels || state.spot_levels || {}} />

      {/* RS-VCP-OI Telemetry & 1m Bar Capture */}
      <div className="hud-card" style={{ padding: '0.9rem 1.2rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.8rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
          <Database size={15} color="#38bdf8" />
          <span className="qt-section-title">Research Telemetry</span>
          <span className="qt-badge qt-badge-cyan">1m Option Bars: {so.option_bars_1m_count ?? 0}</span>
          {Object.keys(rsvcpCounts).length === 0 ? (
            <span className="qt-badge qt-badge-amber">RS-VCP-OI Decisions: 0 logged</span>
          ) : (
            Object.entries(rsvcpCounts).map(([k, v]) => (
              <span key={k} className={`qt-badge ${k.includes('APPROVED') ? 'qt-badge-emerald' : 'qt-badge-rose'}`}>
                {k}: {v}
              </span>
            ))
          )}
        </div>
        <div className="qt-subtle mono">
          <Activity size={12} style={{ verticalAlign: 'middle', marginRight: '0.3rem' }} />
          Hold Policy: 45m max / 30m stall · ORB OFF
        </div>
      </div>

      {/* Side-by-Side Recent Stock Options & Open Positions */}
      <div className="qt-grid-2">
        <div className="hud-card" style={{ padding: '1rem 1.15rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.65rem' }}>
            <span className="qt-section-title">Recent Stock Options Trades (Paper)</span>
            <Link to="/stock-options-paper-trading" className="qt-subtle" style={{ color: '#38bdf8', textDecoration: 'none' }}>View All →</Link>
          </div>
          {(so.recent_paper_trades || []).length === 0 ? (
            <div className="qt-subtle" style={{ padding: '1rem 0', textAlign: 'center' }}>No paper stock option trades recorded yet.</div>
          ) : (
            <div className="table-wrapper">
              <table className="fintech-table">
                <thead><tr><th>Contract</th><th>Entry → Exit</th><th>Charges</th><th>Net P&amp;L</th></tr></thead>
                <tbody>
                  {(so.recent_paper_trades || []).slice(0, 6).map((t) => {
                    const net = Number(t.net_pnl || 0);
                    return (
                      <tr key={t.trade_id}>
                        <td className="mono" style={{ color: '#f8fafc', fontWeight: 600 }}>{t.symbol}</td>
                        <td className="mono qt-subtle">₹{Number(t.entry_price || 0).toFixed(2)} → ₹{Number(t.exit_price || 0).toFixed(2)}</td>
                        <td className="mono qt-subtle">-₹{Number(t.charges || 0).toFixed(2)}</td>
                        <td className={`mono ${net >= 0 ? 'profit-text' : 'loss-text'}`} style={{ fontWeight: 700 }}>{fmtSigned(net)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="hud-card" style={{ padding: '1rem 1.15rem' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.65rem' }}>
            <span className="qt-section-title">Active Options Exposure (Index + Stock)</span>
            <Link to="/orders" className="qt-subtle" style={{ color: '#38bdf8', textDecoration: 'none' }}>Order Book →</Link>
          </div>
          {positions.length === 0 && (so.open_paper || []).length === 0 && (so.open_live || []).length === 0 ? (
            <div className="qt-subtle" style={{ padding: '1rem 0', textAlign: 'center' }}>
              No open Index or Stock Option positions right now. Scanners &amp; shadow bridges remain active.
            </div>
          ) : (
            <div className="table-wrapper">
              <table className="fintech-table">
                <thead><tr><th>Symbol</th><th>Desk</th><th>Qty</th><th>LTP</th><th>uPnL</th></tr></thead>
                <tbody>
                  {positions.map((p) => (
                    <tr key={`idx-${p.symbol}`}>
                      <td className="mono" style={{ color: '#fff' }}>{p.symbol}</td>
                      <td><span className="qt-badge qt-badge-cyan">INDEX</span></td>
                      <td className="mono">{p.quantity}</td>
                      <td className="mono">₹{Number(p.current_ltp || 0).toFixed(2)}</td>
                      <td className={`mono ${(p.unrealized_pnl || 0) >= 0 ? 'profit-text' : 'loss-text'}`}>{fmtSigned(p.unrealized_pnl)}</td>
                    </tr>
                  ))}
                  {(so.open_live || []).map((p) => (
                    <tr key={`sol-${p.symbol}`}>
                      <td className="mono" style={{ color: '#fff' }}>{p.symbol}</td>
                      <td><span className="qt-badge qt-badge-rose">STK LIVE</span></td>
                      <td className="mono">{p.quantity}</td>
                      <td className="mono">₹{Number(p.current_ltp || 0).toFixed(2)}</td>
                      <td className={`mono ${(p.unrealized_pnl || 0) >= 0 ? 'profit-text' : 'loss-text'}`}>{fmtSigned(p.unrealized_pnl)}</td>
                    </tr>
                  ))}
                  {(so.open_paper || []).map((p) => (
                    <tr key={`sop-${p.symbol}`}>
                      <td className="mono" style={{ color: '#fff' }}>{p.symbol}</td>
                      <td><span className="qt-badge qt-badge-emerald">STK PAPER</span></td>
                      <td className="mono">{p.quantity}</td>
                      <td className="mono">₹{Number(p.current_ltp || 0).toFixed(2)}</td>
                      <td className={`mono ${(p.unrealized_pnl || 0) >= 0 ? 'profit-text' : 'loss-text'}`}>{fmtSigned(p.unrealized_pnl)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      {positions.length > 0 && (
        <PositionsTable positions={positions} onExitPosition={onExitPosition} showVenueTabs={true} title="Manage Active Index Positions" />
      )}
    </div>
  );
}
