"""Canonical A2UI v1.0 compiler and raw message envelope normalizer."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from harness.plugins.a2ui.catalog import (
    _SURFACE_ID_RE,
    A2UI_PROTOCOL_VERSION,
    A2UIConfig,
    resolve_a2ui_config,
)
from harness.plugins.a2ui.flattener import ComponentFlattener, rewrite_root_id
from harness.plugins.a2ui.validators import (
    A2UIValidationError,
    decode_v08_contents,
    validate_component_graph,
    validate_data_model_keys,
    validate_pointer_path,
)


@dataclass(frozen=True, slots=True)
class CompiledA2UISurface:
    """Validated canonical A2UI v1.0 surface ready for persistence and UI rendering."""

    surface_id: str
    title: str | None
    operation: str
    messages: list[dict[str, Any]]
    component_count: int
    actions: list[str]
    model_summary: dict[str, Any]
    embed_payload: dict[str, Any]


def normalize_raw_messages(
    raw_messages: Sequence[Mapping[str, Any]],
    *,
    default_surface_id: str | None,
    errors: list[str],
    config: A2UIConfig | None = None,
) -> tuple[str, list[dict[str, Any]], int, list[str], str | None]:
    """Normalize raw A2UI v0.8/v0.9/v1.0 envelope messages into canonical v1.0 messages."""
    cfg = config or A2UIConfig()
    normalized: list[dict[str, Any]] = []
    resolved_surface_id = default_surface_id or ''
    resolved_title: str | None = None
    all_components: list[dict[str, Any]] = []
    actions: list[str] = []
    has_create = False
    pending_root_hint: str | None = None

    for idx, msg in enumerate(raw_messages):
        if not isinstance(msg, Mapping):
            errors.append(f'messages[{idx}] must be an object')
            continue

        envelope: dict[str, Any] = {'version': A2UI_PROTOCOL_VERSION}
        if 'createSurface' in msg or 'beginRendering' in msg:
            body = dict(msg.get('createSurface') or msg.get('beginRendering') or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].createSurface missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            body.setdefault('catalogId', cfg.catalog_id)
            root_hint = body.pop('root', None)
            if isinstance(root_hint, str) and root_hint.strip():
                pending_root_hint = root_hint.strip()
            if isinstance(body.get('components'), list):
                flattener = ComponentFlattener(errors, config=cfg)
                raw_comps = rewrite_root_id(list(body['components']), pending_root_hint)
                for raw_comp in raw_comps:
                    flattener.add_component(raw_comp)
                body['components'] = flattener.flat
                all_components.extend(flattener.flat)
                actions.extend(flattener.actions)
            if isinstance(body.get('dataModel'), Mapping):
                validate_data_model_keys(body['dataModel'], errors, context=f'messages[{idx}].dataModel')
            if isinstance(body.get('@metadata'), Mapping) and isinstance(body['@metadata'].get('title'), str):
                resolved_title = body['@metadata']['title']
            envelope['createSurface'] = body
            has_create = True
        elif 'updateComponents' in msg or 'surfaceUpdate' in msg:
            body = dict(msg.get('updateComponents') or msg.get('surfaceUpdate') or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].updateComponents missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            raw_list = body.get('components')
            if not isinstance(raw_list, list):
                errors.append(f'messages[{idx}].updateComponents.components must be a list')
            else:
                flattener = ComponentFlattener(errors, config=cfg)
                raw_comps = rewrite_root_id(list(raw_list), pending_root_hint)
                for raw_comp in raw_comps:
                    flattener.add_component(raw_comp)
                body['components'] = flattener.flat
                all_components.extend(flattener.flat)
                actions.extend(flattener.actions)
            envelope['updateComponents'] = body
        elif 'updateDataModel' in msg or 'dataModelUpdate' in msg:
            body = dict(msg.get('updateDataModel') or msg.get('dataModelUpdate') or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].updateDataModel missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            if 'path' in body and body['path'] is not None:
                validate_pointer_path(str(body['path']), errors, context=f'messages[{idx}].updateDataModel.path')
            if 'contents' in body and isinstance(body['contents'], list) and 'value' not in body:
                body['value'] = decode_v08_contents(body.pop('contents'))
            elif 'value' not in body:
                # v0.9 omitted value means delete -> canonical v1.0 explicit null
                body['value'] = None
            if isinstance(body.get('value'), Mapping):
                validate_data_model_keys(body['value'], errors, context=f'messages[{idx}].updateDataModel.value')
            envelope['updateDataModel'] = body
        elif 'deleteSurface' in msg:
            body = dict(msg['deleteSurface'] or {})
            sid = str(body.get('surfaceId') or resolved_surface_id or '').strip()
            if not sid:
                errors.append(f'messages[{idx}].deleteSurface missing surfaceId')
            else:
                resolved_surface_id = resolved_surface_id or sid
                body['surfaceId'] = sid
            envelope['deleteSurface'] = body
        else:
            errors.append(f'messages[{idx}] has unknown A2UI envelope key')
            continue

        normalized.append(envelope)

    if all_components:
        validate_component_graph(
            all_components,
            errors,
            require_root=has_create,
            max_components=cfg.max_components,
            max_depth=cfg.max_depth,
        )

    return resolved_surface_id, normalized, len(all_components), actions, resolved_title


def compile_and_validate_a2ui(
    *,
    surface_id: str | None = None,
    components: Sequence[Mapping[str, Any]] | None = None,
    data_model: Mapping[str, Any] | None = None,
    title: str | None = None,
    root_id: str | None = None,
    operation: str = 'create_or_update',
    send_data_model: bool = False,
    messages: Sequence[Mapping[str, Any]] | None = None,
    config: A2UIConfig | Mapping[str, Any] | None = None,
) -> CompiledA2UISurface:
    """Compile ergonomic or raw A2UI v0.9/v1.0 inputs into canonical validated A2UI v1.0."""
    cfg = resolve_a2ui_config(config)
    errors: list[str] = []

    if messages is not None:
        resolved_sid, canonical_messages, comp_count, actions, msg_title = normalize_raw_messages(
            messages, default_surface_id=surface_id, errors=errors, config=cfg
        )
        final_title = title or msg_title
        op_name = operation
    else:
        resolved_sid = str(surface_id or '').strip()
        if not resolved_sid:
            errors.append('surface_id is required when messages is not provided')
        op_name = str(operation or 'create_or_update').strip()
        if op_name not in {'create_or_update', 'update_components', 'update_data_model', 'delete'}:
            errors.append(f'Unsupported A2UI operation {op_name!r}')

        canonical_messages = []
        comp_count = 0
        actions = []
        final_title = title

        if data_model is not None:
            if not isinstance(data_model, Mapping):
                errors.append('data_model must be a JSON object')
            else:
                validate_data_model_keys(data_model, errors, context='data_model')

        if op_name == 'delete':
            canonical_messages.append({'version': A2UI_PROTOCOL_VERSION, 'deleteSurface': {'surfaceId': resolved_sid}})
        elif op_name == 'update_data_model':
            if data_model is None:
                errors.append('update_data_model requires data_model')
            else:
                canonical_messages.append(
                    {
                        'version': A2UI_PROTOCOL_VERSION,
                        'updateDataModel': {'surfaceId': resolved_sid, 'value': dict(data_model)},
                    }
                )
        else:
            if not isinstance(components, Sequence) or isinstance(components, (str, bytes)) or len(components) == 0:
                errors.append(f'{op_name} requires a non-empty components list')
                flat_components: list[dict[str, Any]] = []
            else:
                flattener = ComponentFlattener(errors, config=cfg)
                rewritten = rewrite_root_id(list(components), root_id)
                for raw_comp in rewritten:
                    flattener.add_component(raw_comp)
                flat_components = flattener.flat
                actions = flattener.actions
                comp_count = len(flat_components)
                validate_component_graph(
                    flat_components,
                    errors,
                    require_root=(op_name == 'create_or_update'),
                    max_components=cfg.max_components,
                    max_depth=cfg.max_depth,
                )

            if op_name == 'create_or_update':
                create_body: dict[str, Any] = {
                    'surfaceId': resolved_sid,
                    'catalogId': cfg.catalog_id,
                    'components': flat_components,
                }
                if send_data_model:
                    create_body['sendDataModel'] = True
                if isinstance(data_model, Mapping):
                    create_body['dataModel'] = dict(data_model)
                if final_title:
                    create_body['@metadata'] = {'title': final_title}
                canonical_messages.append({'version': A2UI_PROTOCOL_VERSION, 'createSurface': create_body})
            elif op_name == 'update_components':
                canonical_messages.append(
                    {
                        'version': A2UI_PROTOCOL_VERSION,
                        'updateComponents': {'surfaceId': resolved_sid, 'components': flat_components},
                    }
                )
                if isinstance(data_model, Mapping):
                    canonical_messages.append(
                        {
                            'version': A2UI_PROTOCOL_VERSION,
                            'updateDataModel': {'surfaceId': resolved_sid, 'value': dict(data_model)},
                        }
                    )

    if not resolved_sid or not _SURFACE_ID_RE.match(resolved_sid):
        errors.append(f'Invalid surface_id {resolved_sid!r}; expected 1-128 chars matching [a-zA-Z0-9._:-]')

    if not canonical_messages and not errors:
        errors.append('No A2UI messages produced')

    embed_payload: dict[str, Any] = {
        'type': 'a2ui',
        'version': A2UI_PROTOCOL_VERSION,
        'surfaceId': resolved_sid,
        'messages': canonical_messages,
    }
    if final_title:
        embed_payload['title'] = final_title

    encoded_bytes = len(json.dumps(embed_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    if encoded_bytes > cfg.max_inline_bytes:
        errors.append(f'Serialized A2UI payload size {encoded_bytes} bytes exceeds limit {cfg.max_inline_bytes}')

    if errors:
        raise A2UIValidationError(errors)

    unique_actions = list(dict.fromkeys(actions))
    model_summary: dict[str, Any] = {
        'status': 'rendered',
        'surface_id': resolved_sid,
        'operation': op_name,
        'component_count': comp_count,
    }
    if final_title:
        model_summary['title'] = final_title
    if unique_actions:
        model_summary['actions'] = unique_actions

    return CompiledA2UISurface(
        surface_id=resolved_sid,
        title=final_title,
        operation=op_name,
        messages=canonical_messages,
        component_count=comp_count,
        actions=unique_actions,
        model_summary=model_summary,
        embed_payload=embed_payload,
    )
