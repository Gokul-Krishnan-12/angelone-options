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

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 bg-[#14151A] border border-[#262932] rounded-xl p-5">
        <div>
          <h1 className="text-xl font-bold text-white flex items-center gap-2">
            <Activity className="w-5 h-5 text-orange-400" />
            Institutional Intelligence & Swing (MIS / CNC)
          </h1>
          <p className="text-xs text-gray-400 mt-1">
            NSE EOD Participant OI + Delivery %, BSE/NSE Corporate Filings, VPIN/CVD & Mode-3 Depth
          </p>
        </div>
        <button
          onClick={syncEOD}
          disabled={syncing}
          className="px-4 py-2 rounded-lg bg-orange-500 hover:bg-orange-600 text-white text-xs font-semibold flex items-center gap-2 disabled:opacity-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${syncing ? 'animate-spin' : ''}`} />
          {syncing ? 'Syncing NSE EOD...' : 'Sync NSE EOD'}
        </button>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="bg-[#14151A] border border-[#262932] rounded-xl p-4">
          <div className="text-xs text-gray-400">Engine Mode</div>
          <div className="text-lg font-bold text-emerald-400 mt-1">{status.mode || 'PAPER'} ({status.status || 'RUNNING'})</div>
        </div>
        <div className="bg-[#14151A] border border-[#262932] rounded-xl p-4">
          <div className="text-xs text-gray-400">Active Strategies</div>
          <div className="text-sm font-semibold text-white mt-1">MIS Equity + Swing CNC</div>
        </div>
        <div className="bg-[#14151A] border border-[#262932] rounded-xl p-4">
          <div className="text-xs text-gray-400">Footprint Events</div>
          <div className="text-lg font-bold text-white mt-1">{status.footprint_events ?? 0}</div>
        </div>
        <div className="bg-[#14151A] border border-[#262932] rounded-xl p-4">
          <div className="text-xs text-gray-400">EOD OI / Filings</div>
          <div className="text-lg font-bold text-white mt-1">
            {status.eod_participant_rows ?? 0} / {status.corporate_filings ?? 0}
          </div>
        </div>
      </div>

      <div className="bg-[#14151A] border border-[#262932] rounded-xl overflow-hidden">
        <div className="px-5 py-3 border-b border-[#262932] text-sm font-semibold text-white">
          Institutional Footprint Signals
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#1A1C23] text-gray-400 border-b border-[#262932]">
              <tr>
                <th className="px-4 py-3">Time (IST)</th>
                <th className="px-4 py-3">Symbol</th>
                <th className="px-4 py-3">Asset Class</th>
                <th className="px-4 py-3">Regime</th>
                <th className="px-4 py-3">Direction</th>
                <th className="px-4 py-3">IFS Score</th>
                <th className="px-4 py-3">AI Gate</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#262932] text-gray-200">
              {signals.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-gray-500">
                    No institutional footprint signals recorded yet. Click "Sync NSE EOD" or wait for market hours.
                  </td>
                </tr>
              ) : (
                signals.map((s, idx) => (
                  <tr key={s.event_id || idx} className="hover:bg-[#1A1C23]">
                    <td className="px-4 py-3">{s.timestamp_ist}</td>
                    <td className="px-4 py-3 font-semibold text-white">{s.symbol}</td>
                    <td className="px-4 py-3">{s.asset_class}</td>
                    <td className="px-4 py-3">{s.regime}</td>
                    <td className="px-4 py-3">
                      <span className={`px-2 py-0.5 rounded font-semibold ${s.direction === 'BULLISH' ? 'bg-emerald-500/15 text-emerald-400' : 'bg-red-500/15 text-red-400'}`}>
                        {s.direction}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-bold">{s.ifs_score}</td>
                    <td className="px-4 py-3">{s.ai_decision || 'NOT_CALLED'}</td>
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

