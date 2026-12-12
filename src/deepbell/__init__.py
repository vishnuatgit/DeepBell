"""DeepBell: a service that watches its own CPU and memory and opens incidents.

from deepbell import Detector, Sampler, Incident, Monitor
from deepbell.fastapi import add_deepbell   # needs the "fastapi" extra
"""

from .detector import Detector, DetectorConfig, Observation
from .incident import Incident
from .monitor import Monitor
from .sampler import Sample, Sampler

__version__ = "0.1.1"
__all__ = [
    "Detector",
    "DetectorConfig",
    "Incident",
    "Monitor",
    "Observation",
    "Sample",
    "Sampler",
    "__version__",
]
