"""Safe YAML parsing for the thousands of files read during indexing and ranking."""

import yaml

# Wheels normally include libyaml. Keep pure Python installations working too.
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_yaml(stream):
    return yaml.load(stream, Loader=_SAFE_LOADER)
