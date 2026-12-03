"""Build privacy-safe OpenDRG/OpenCHS shadow comparison records."""
import hashlib
import re


_HASH = re.compile(r'^[0-9a-f]{64}$')
_DRG_FIELDS = ('status', 'group', 'adrg', 'mdc', 'severity', 'is_valid')
_DIP_FIELDS = ('status', 'group', 'is_valid')


def _identity_hash(value, salt):
    if not isinstance(value, str) or not value:
        raise ValueError('shadow identity must be a non-empty string')
    if not isinstance(salt, str) or not salt:
        raise ValueError('shadow hash salt is required')
    return hashlib.sha256((salt + '\0' + value).encode('utf-8')).hexdigest()


def _summary(result, *, system):
    if result is None:
        return None
    if not isinstance(result, dict):
        raise ValueError('shadow result must be an object or null')
    summary = {
        'status': result.get('status'),
        'group': result.get('group', result.get('drg_code')),
        'adrg': result.get('adrg', result.get('adrg_code')),
        'mdc': result.get('mdc', result.get('mdc_code')),
        'severity': result.get('severity'),
        'is_valid': result.get('is_valid'),
    }
    fields = _DRG_FIELDS if system == 'DRG' else _DIP_FIELDS
    # DIP has no DRG hierarchy or severity in this contract. Rejecting these
    # fields prevents accidental persistence of a DRG-shaped DIP result.
    if system == 'DIP' and any(summary[key] is not None for key in ('adrg', 'mdc', 'severity')):
        raise ValueError('DIP shadow result cannot contain DRG hierarchy or severity')
    return {key: summary[key] for key in fields if summary[key] is not None}


def build_shadow_diff(*, tenant_id, encounter_id, system, opendrg, openchs,
                      package_revision, artifact_hash, hash_salt,
                      decision='shadow_only'):
    """Return a stable, plaintext-case-free shadow diff record.

    The salt is deliberately required so callers cannot accidentally create
    dictionary-attackable unsalted identifiers. Raw backend responses are not
    copied into the record.
    """
    if system not in ('DRG', 'DIP'):
        raise ValueError('shadow system must be DRG or DIP')
    if not isinstance(package_revision, str) or not package_revision:
        raise ValueError('shadow package_revision is required')
    if not isinstance(artifact_hash, str) or not _HASH.fullmatch(artifact_hash):
        raise ValueError('shadow artifact_hash must be lowercase sha256')
    if decision not in ('shadow_only', 'canary_candidate', 'blocked'):
        raise ValueError('invalid shadow decision')
    left, right = _summary(opendrg, system=system), _summary(openchs, system=system)
    fields = _DRG_FIELDS if system == 'DRG' else _DIP_FIELDS
    changed = [field for field in fields
               if (left or {}).get(field) != (right or {}).get(field)]
    return {
        'tenant_id_hash': _identity_hash(tenant_id, hash_salt),
        'encounter_id_hash': _identity_hash(encounter_id, hash_salt),
        'system': system,
        'opendrg': left,
        'openchs': right,
        'changed_fields': changed,
        'package_revision': package_revision,
        'artifact_hash': artifact_hash,
        'decision': decision,
    }


__all__ = ['build_shadow_diff']
