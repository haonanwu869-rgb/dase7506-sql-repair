"""Official create_agent interface with the frozen v25 default configuration."""
from pathlib import Path
from joint_plus import create_agent as _create_agent


def create_agent(checkpoint=None):
    return _create_agent(checkpoint or Path(__file__).with_name('v25.json'))
