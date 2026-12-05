"""
Forward Outcome Attribution Worker.
Records +15m, +60m, EOD, +3D returns and MFE/MAE for every footprint event
to close the empirical feedback loop and prune non-predictive EvidenceTags.
"""

from typing import Dict, Any, Optional
from smartapi_trader.intelligence.intel_storage import InstitutionalIntelStorage


class OutcomeAttributionWorker:
    """Computes forward returns and updates signal_outcomes in institutional_intel.db."""

    def __init__(self, storage: Optional[InstitutionalIntelStorage] = None):
        self.storage = storage or InstitutionalIntelStorage()

    def record_horizon_outcome(
        self,
        event_id: str,
        ref_spot_price: float,
        horizon_key: str,
        current_spot_price: float,
        mfe_pct: Optional[float] = None,
        mae_pct: Optional[float] = None,
        realized_net_r: Optional[float] = None
    ) -> Dict[str, Any]:
        if ref_spot_price <= 0 or current_spot_price <= 0:
            return {}
        ret_pct = round(((current_spot_price - ref_spot_price) / ref_spot_price) * 100.0, 3)
        updates: Dict[str, Any] = {horizon_key: ret_pct}
        if mfe_pct is not None:
            updates["mfe_60m_pct"] = round(mfe_pct, 3)
        if mae_pct is not None:
            updates["mae_60m_pct"] = round(mae_pct, 3)
        if realized_net_r is not None:
            updates["realized_net_r"] = round(realized_net_r, 3)
        if horizon_key in ("ret_eod_pct", "ret_3d_pct"):
            updates["outcome_status"] = "COMPLETE"
        self.storage.update_signal_outcome(event_id, updates)
        return updates

