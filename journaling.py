"""
journaling.py — Multi-level journaling for production auditability.

5 separate logs:

1. market_journal — raw tick/regime state
2. decision_journal — why trades happened
3. execution_journal — broker behavior
4. risk_journal — rejected trades
5. attribution_journal — feature contributions

Each appends to JSONL for streaming + searchability.
"""
import json
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional

log = logging.getLogger(__name__)


class MultiLevelJournal:
    """Production journaling system."""

    def __init__(self, journal_dir: str = "./journals"):
        self.journal_dir = Path(journal_dir)
        self.journal_dir.mkdir(parents=True, exist_ok=True)

        self.market_file = self.journal_dir / "market_journal.jsonl"
        self.decision_file = self.journal_dir / "decision_journal.jsonl"
        self.execution_file = self.journal_dir / "execution_journal.jsonl"
        self.risk_file = self.journal_dir / "risk_journal.jsonl"
        self.attribution_file = self.journal_dir / "attribution_journal.jsonl"

    def log_market_state(self, data: Dict[str, Any]) -> None:
        """Raw market/regime state."""
        entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "type": "market_state",
            **data,
        }
        self._append(self.market_file, entry)

    def log_decision(self, data: Dict[str, Any]) -> None:
        """Why a trade was accepted/rejected."""
        entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "type": "decision",
            **data,
        }
        self._append(self.decision_file, entry)

    def log_execution(self, data: Dict[str, Any]) -> None:
        """Broker behavior: orders, fills, rejections."""
        entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "type": "execution",
            **data,
        }
        self._append(self.execution_file, entry)

    def log_risk_rejection(self, data: Dict[str, Any]) -> None:
        """Trades rejected by risk engine."""
        entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "type": "risk_rejection",
            **data,
        }
        self._append(self.risk_file, entry)

    def log_attribution(self, data: Dict[str, Any]) -> None:
        """Per-trade feature attribution breakdown."""
        entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "type": "attribution",
            **data,
        }
        self._append(self.attribution_file, entry)

    def _append(self, filepath: Path, entry: Dict) -> None:
        """Atomic append to JSONL."""
        try:
            with open(filepath, 'a') as f:
                f.write(json.dumps(entry) + '\n')
        except Exception as e:
            log.error(f"Failed to write to {filepath}: {e}")

    def summarize_session(self, session_id: str) -> Dict[str, int]:
        """Count entries per journal type."""
        summary = {
            "market_events": self._count_lines(self.market_file),
            "decisions": self._count_lines(self.decision_file),
            "executions": self._count_lines(self.execution_file),
            "risk_rejections": self._count_lines(self.risk_file),
            "attributions": self._count_lines(self.attribution_file),
        }
        log.info(f"Session {session_id} summary: {summary}")
        return summary

    @staticmethod
    def _count_lines(filepath: Path) -> int:
        """Count lines in file."""
        if not filepath.exists():
            return 0
        with open(filepath, 'r') as f:
            return sum(1 for _ in f)

    def export_trade_record(self, order_id: str) -> Dict[str, Any]:
        """
        Reconstruct full trade record from all journals.
        
        Returns complete audit trail for a trade.
        """
        record = {
            "order_id": order_id,
            "decision": self._search_journal(self.decision_file, order_id),
            "executions": self._search_journal_multi(self.execution_file, order_id),
            "attribution": self._search_journal(self.attribution_file, order_id),
        }
        return record

    @staticmethod
    def _search_journal(filepath: Path, search_key: str) -> Optional[Dict]:
        """Search JSONL for order_id."""
        if not filepath.exists():
            return None
        with open(filepath, 'r') as f:
            for line in f:
                entry = json.loads(line)
                if entry.get("order_id") == search_key or entry.get("id") == search_key:
                    return entry
        return None

    @staticmethod
    def _search_journal_multi(filepath: Path, search_key: str) -> list:
        """Search JSONL for all matching entries."""
        results = []
        if not filepath.exists():
            return results
        with open(filepath, 'r') as f:
            for line in f:
                entry = json.loads(line)
                if entry.get("order_id") == search_key or entry.get("id") == search_key:
                    results.append(entry)
        return results


# Global journal instance
_journal: Optional[MultiLevelJournal] = None


def get_journal() -> MultiLevelJournal:
    """Get or create global journal."""
    global _journal
    if _journal is None:
        _journal = MultiLevelJournal()
    return _journal
