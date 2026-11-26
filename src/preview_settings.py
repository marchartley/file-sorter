"""Read and validate the preview configuration shared by both GUIs."""

import argparse
from dataclasses import dataclass, fields
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


DEFAULT_PATH = Path(__file__).resolve().parents[1] / 'preview_config.toml'
PREVIEW_TYPES = {
    '3d',
    'auto',
    'none',
    'hex',
    'image',
    'archive',
    'pdf',
    'office',
    'text',
    'sqlite',
    'font',
    'xml',
    'fbx',
}
SETTINGS_KEYS = {
    'groups',
    'preview_overrides',
    'default_preview',
    'office_conversion',
    'limits',
}


@dataclass(frozen=True)
class PreviewLimits:
    text_bytes: int
    archive_entries: int
    xml_nodes: int
    sorter_image_pixels: int | None
    duplicate_image_pixels: int | None


@dataclass(frozen=True)
class PreviewSettings:
    sort_order: dict[str, int]
    group_names: tuple[str, ...]
    previews: dict[str, str]
    default_preview: str
    office_conversion: bool
    limits: PreviewLimits

    @property
    def group_count(self):
        return len(self.group_names)

    def group(self, path):
        return self.sort_order.get(extension(path), self.group_count)

    def preview_for(self, path):
        return self.previews.get(extension(path), self.default_preview)


def extension(path):
    return path.suffix.lower().lstrip('.')


def validate_keys(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f'{label} must be a table')
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f'{label} has unknown keys: {", ".join(sorted(unknown))}')


def require_keys(value, keys, label):
    validate_keys(value, keys, label)
    missing = keys - value.keys()
    if missing:
        raise ValueError(f'{label} is missing keys: {", ".join(sorted(missing))}')


def preview_type(value, label):
    if not isinstance(value, str) or value not in PREVIEW_TYPES:
        raise ValueError(f'{label} must be one of: {", ".join(sorted(PREVIEW_TYPES))}')
    return value


def normalize_extension(value):
    if isinstance(value, str):
        ext = value.strip().lower().removeprefix('.')
        if ext and not any(char.isspace() or char in './\\' for char in ext):
            return ext
    raise ValueError(f'Invalid file extension: {value!r}')


def parse_settings(data):
    groups = data['groups']
    if not isinstance(groups, list):
        raise ValueError('groups must be a list')
    sort_order = {}
    group_names = []
    previews = {}
    for index, group in enumerate(groups):
        label = f'groups[{index}]'
        validate_keys(group, {'name', 'extensions', 'preview'}, label)
        name = group.get('name')
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f'{label}.name must be a nonempty string')
        group_names.append(name.strip())
        entries = group.get('extensions')
        if not isinstance(entries, list):
            raise ValueError(f'{label}.extensions must be a list')
        renderer = preview_type(group.get('preview'), f'{label}.preview')
        for entry in entries:
            ext = normalize_extension(entry)
            if ext in sort_order:
                raise ValueError(
                    f'Extension appears in more than one group entry: {ext}'
                )
            sort_order[ext] = index
            previews[ext] = renderer

    overrides = data['preview_overrides']
    if not isinstance(overrides, dict):
        raise ValueError('preview_overrides must be a table')
    seen = set()
    for entry, renderer in overrides.items():
        ext = normalize_extension(entry)
        if ext in seen:
            raise ValueError(f'Extension has more than one preview override: {ext}')
        seen.add(ext)
        previews[ext] = preview_type(renderer, f'preview_overrides.{entry}')

    limits = {}
    for key, value in data['limits'].items():
        image_limit = key in {'sorter_image_pixels', 'duplicate_image_pixels'}
        minimum = 0 if image_limit else 1
        if type(value) is not int or value < minimum:
            raise ValueError(f'limits.{key} must be an integer of at least {minimum}')
        limits[key] = None if image_limit and value == 0 else value
    if type(data['office_conversion']) is not bool:
        raise ValueError('office_conversion must be true or false')
    return PreviewSettings(
        sort_order,
        tuple(group_names),
        previews,
        preview_type(data['default_preview'], 'default_preview'),
        data['office_conversion'],
        PreviewLimits(**limits),
    )


def load_preview_settings(path=None):
    with DEFAULT_PATH.open('rb') as stream:
        defaults = tomllib.load(stream)
    limit_keys = {field.name for field in fields(PreviewLimits)}
    require_keys(defaults, SETTINGS_KEYS, 'Default preview configuration')
    require_keys(defaults['limits'], limit_keys, 'Default limits')
    if path is None:
        return parse_settings(defaults)

    with Path(path).open('rb') as stream:
        overrides = tomllib.load(stream)
    validate_keys(overrides, SETTINGS_KEYS, 'Preview configuration')
    limits = overrides.get('limits', {})
    validate_keys(limits, limit_keys, 'limits')
    return parse_settings(
        {
            **defaults,
            **overrides,
            'limits': {**defaults['limits'], **limits},
        }
    )


def settings_from_args(description, *, with_source=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        '--preview-config',
        type=Path,
        metavar='FILE',
        help='TOML overrides for the default preview configuration',
    )
    if with_source:
        parser.add_argument(
            'folder', type=Path, nargs='?', help='Source folder to review'
        )
    args = parser.parse_args()
    try:
        settings = load_preview_settings(args.preview_config)
    except (OSError, ValueError) as error:
        parser.error(f'Invalid preview configuration: {error}')
    return (settings, args.folder) if with_source else settings
