"""Calibration version governance: persistent calibration editions and system adjudication.

Two independent version axes are recorded on every inspection receipt:

* dictionary edition (``reed_dict_publisher.LexiconEditionRecord``): lexicon graph,
  lot rules and the calibration parameters bundled at release time;
* calibration version (``CalibrationVersion``): either ``BUNDLED`` with a dictionary
  edition or an ``ONLINE_FINETUNE`` proposal that the governor may allow to take
  effect independently.
"""

from .contracts import (
    AdjudicationMode,
    CalibrationAdjudication,
    CalibrationSource,
    CalibrationStatus,
    CalibrationVersion,
    GovernanceConfig,
)
from .calibration_store import SqliteCalibrationStore
from .governor import CalibrationGovernor, CalibrationGovernanceService, new_online_calibration_id

__all__ = [
    "AdjudicationMode",
    "CalibrationAdjudication",
    "CalibrationGovernor",
    "CalibrationGovernanceService",
    "CalibrationSource",
    "CalibrationStatus",
    "CalibrationVersion",
    "GovernanceConfig",
    "SqliteCalibrationStore",
    "new_online_calibration_id",
]
