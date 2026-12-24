import React from 'react';
import { NavLink } from 'react-router-dom';
import {
  Briefcase,
  PlayCircle,
  Activity,
  FileText,
  Clock,
  Settings,
  BookOpen,
  Flame,
  X,
  Search,
  Zap,
  ShieldCheck,
  TrendingUp,
  BarChart3
} from 'lucide-react';
import { formatINR } from './MetricsHud';

export default function Sidebar({ state, isOpen, onClose }) {
  const links = [
    { to: '/', label: 'Overview', icon: Briefcase },
    { to: '/index-options', label: 'Index Options', icon: BarChart3 },
    { to: '/overnight-ai-planner', label: 'Intraday AI Scanner', icon: Search },
    { to: '/stock-options-paper-trading', label: 'Stock Options Paper', icon: ShieldCheck },
    { to: '/stock-options-trading', label: 'Stock Options Live', icon: Zap },
    { to: '/swing-trading', label: 'Swing Trading (CNC)', icon: TrendingUp },
    { to: '/orders', label: 'Orders & Positions', icon: FileText },
    { to: '/workflow', label: 'Trading Logic & Guide', icon: BookOpen },
    { to: '/logs', label: 'Activity Logs', icon: Clock },
    { to: '/settings', label: 'Settings & Broker', icon: Settings },
  ];


  const rmsNet = state.broker_rms?.net ?? 0;
  const isLiveSynced = Boolean(state.broker_rms?.is_live_synced);

  return (
    <>
      {/* Mobile Drawer Backdrop */}
      <div
        className={`sidebar-backdrop ${isOpen ? 'show' : ''}`}
        onClick={onClose}
        aria-hidden="true"
      />

      <aside className={`sidebar ${isOpen ? 'mobile-open' : ''}`}>
        <div className="sidebar-top">
          {/* Brand Header */}
          <div className="sidebar-brand">
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.65rem' }}>
              <div className="brand-icon-box" style={{ background: 'linear-gradient(135deg, #0ea5e9 0%, #6366f1 100%)' }}>
                <Flame size={18} />
              </div>
              <div>
                <h1 className="brand-name">QuantDesk Pro</h1>
                <div className="brand-tag">Options · Swing CNC</div>
              </div>
            </div>

            {/* Mobile Close Button */}
            <button
              className="sidebar-close-btn"
              onClick={onClose}
              title="Close menu"
              aria-label="Close menu"
            >
              <X size={18} />
            </button>
          </div>

          {/* Navigation Links */}
          <nav className="sidebar-nav">
            {links.map((item) => {
              const Icon = item.icon;
              return (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.to === '/'}
                  onClick={() => onClose?.()}
                  className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                >
                  <Icon size={16} />
                  <span>{item.label}</span>
                </NavLink>
              );
            })}
          </nav>
        </div>

        {/* Minimal Footer */}
        <div className="sidebar-bottom">
          <div className="sidebar-bottom-row">
            <span>Venue:</span>
            <span style={{ color: isLiveSynced ? 'var(--accent-emerald)' : 'var(--text-muted)' }}>
              {isLiveSynced ? 'Angel One' : 'Paper Sim'}
            </span>
          </div>
          <div className="sidebar-bottom-row">
            <span>Capital:</span>
            <span className="mono" style={{ color: '#fff' }}>{formatINR(rmsNet)}</span>
          </div>
        </div>
      </aside>
    </>
  );
}
