from __future__ import annotations

import copy
import inspect
import logging
import re
from functools import cache, partial, update_wrapper, wraps
from typing import Any, Awaitable, Callable, Optional, Type, get_args, get_type_hints

from fastapi import HTTPException
from langchain_core.utils.function_calling import (
    convert_to_openai_function as convert_pydantic_model_to_openai_function_spec,
)
from pydantic import BaseModel, Field, create_model
from pydantic.fields import FieldInfo

from weai.models.config import Config
from weai.models.tools import Tools
from weai.models.users import UserModel
from weai.utils.json_codec import JSONCodec

log = logging.getLogger(__name__)


async def get_async_tool_function_and_apply_extra_params(
    function: Callable, extra_params: dict, function_introspection=None
) -> Callable[..., Awaitable]:
    if function_introspection is None:
        sig = inspect.signature(function)
        try:
            type_hints = get_type_hints(function)
        except Exception:
            type_hints = {}
    else:
        sig, type_hints = function_introspection

    def coerce_kwargs(kwargs):
        for name, value in kwargs.items():
            if name not in sig.parameters or value is None:
                continue

            annotation = type_hints.get(name, sig.parameters[name].annotation)
            args = set(get_args(annotation))
            if isinstance(value, str) and (annotation is int or args == {int, type(None)}):
                kwargs[name] = int(value)
            elif (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and (annotation is str or args == {str, type(None)})
            ):
                kwargs[name] = str(value)
        return kwargs

    extra_params = {k: v for k, v in extra_params.items() if k in sig.parameters}
    partial_func = partial(function, **extra_params)

    # Remove the 'frozen' keyword arguments from the signature
    # python-genai uses the signature to infer the tool properties for native function calling
    parameters = []
    for name, parameter in sig.parameters.items():
        # Exclude keyword arguments that are frozen
        if name in extra_params:
            continue
        # Keep remaining parameters
        parameters.append(parameter)

    new_sig = inspect.Signature(parameters=parameters, return_annotation=sig.return_annotation)

    if inspect.iscoroutinefunction(function):
        # wrap the functools.partial as python-genai has trouble with it
        # https://github.com/googleapis/python-genai/issues/907
        async def new_function(*args, **kwargs):
            return await partial_func(*args, **coerce_kwargs(kwargs))

    else:
        # Make it a coroutine function when it is not already
        async def new_function(*args, **kwargs):
            return partial_func(*args, **coerce_kwargs(kwargs))

    update_wrapper(new_function, function)
    new_function.__signature__ = new_sig

    new_function.__function__ = function  # type: ignore
    new_function.__extra_params__ = extra_params  # type: ignore

    return new_function


async def get_updated_tool_function(function: Callable, extra_params: dict):
    # Get the original function and merge updated params
    __function__ = getattr(function, '__function__', None)
    __extra_params__ = getattr(function, '__extra_params__', None)

    if __function__ is not None and __extra_params__ is not None:
        updated = await get_async_tool_function_and_apply_extra_params(
            __function__,
            {**__extra_params__, **extra_params},
        )
        tool_id = getattr(function, '__tool_id__', None)
        return guard_tool_enabled(tool_id, updated) if tool_id is not None else updated

    return function


def guard_tool_enabled(tool_id: str, function: Callable) -> Callable:
    @wraps(function)
    async def guarded(*args, **kwargs):
        # Resolve again at invocation: a chat may have prepared this callable before a toggle.
        if not await Tools.is_tool_active(tool_id):
            raise HTTPException(status_code=403, detail='Tool is disabled or no longer available')
        return await function(*args, **kwargs)

    guarded.__tool_id__ = tool_id
    return guarded


def parse_description(docstring: str | None) -> str:
    """
    Parse a function's docstring to extract the description.

    Args:
        docstring (str): The docstring to parse.

    Returns:
        str: The description.
    """

    if not docstring:
        return ''

    lines = [line.strip() for line in docstring.strip().split('\n')]
    description_lines: list[str] = []

    for line in lines:
        if re.match(r':param', line) or re.match(r':return', line):
            break

        description_lines.append(line)

    return '\n'.join(description_lines)


def parse_docstring(docstring):
    """
    Parse a function's docstring to extract parameter descriptions in reST format.

    Args:
        docstring (str): The docstring to parse.

    Returns:
        dict: A dictionary where keys are parameter names and values are descriptions.
    """
    if not docstring:
        return {}

    # Regex to match `:param name: description` format
    param_pattern = re.compile(r':param (\w+):\s*(.*)')
    param_descriptions = {}
    current_param = None

    for line in docstring.splitlines():
        line = line.strip()
        match = param_pattern.match(line)
        if match:
            param_name, param_description = match.groups()
            current_param = None if param_name.startswith('__') else param_name
            if current_param:
                param_descriptions[current_param] = param_description
            continue

        if line.startswith(':'):
            current_param = None
            continue

        if current_param and line:
            param_descriptions[current_param] = '\n'.join(filter(None, [param_descriptions[current_param], line]))

    return param_descriptions


def convert_function_to_pydantic_model(func: Callable, function_introspection=None) -> type[BaseModel]:
    """
    Converts a Python function's type hints and docstring to a Pydantic model,
    including support for nested types, default values, and descriptions.

    Args:
        func: The function whose type hints and docstring should be converted.
        model_name: The name of the generated Pydantic model.

    Returns:
        A Pydantic model class.
    """
    if function_introspection is None:
        type_hints = get_type_hints(func)
        signature = inspect.signature(func)
    else:
        signature, type_hints = function_introspection
    parameters = signature.parameters

    docstring = func.__doc__

    function_description = parse_description(docstring)
    function_param_descriptions = parse_docstring(docstring)

    field_defs = {}
    for name, param in parameters.items():
        type_hint = type_hints.get(name, Any)
        default_value = param.default if param.default is not param.empty else ...

        param_description = function_param_descriptions.get(name, None)

        if param_description:
            field_defs[name] = (
                type_hint,
                Field(default_value, description=param_description),
            )
        else:
            field_defs[name] = type_hint, default_value

    model = create_model(func.__name__, **field_defs)
    model.__doc__ = function_description

    return model


def clean_properties(schema: dict):
    if not isinstance(schema, dict):
        return

    if 'anyOf' in schema:
        non_null_types = [t for t in schema['anyOf'] if t.get('type') != 'null']
        if len(non_null_types) == 1:
            schema.update(non_null_types[0])
            del schema['anyOf']
        else:
            schema['anyOf'] = non_null_types

    if 'default' in schema and schema['default'] is None:
        del schema['default']

    # fix missing type
    if 'type' not in schema and 'anyOf' not in schema and 'properties' not in schema:
        schema['type'] = 'string'

    if 'properties' in schema:
        for prop_name, prop_schema in schema['properties'].items():
            clean_properties(prop_schema)

    if 'items' in schema:
        clean_properties(schema['items'])


def clean_openai_tool_schema(spec: dict) -> dict:

    cleaned_spec = copy.deepcopy(spec)

    if 'parameters' in cleaned_spec:
        clean_properties(cleaned_spec['parameters'])

    return cleaned_spec


@cache
def get_builtin_function_introspection(func: Callable):
    try:
        type_hints = get_type_hints(func)
    except Exception:
        type_hints = {}
    return inspect.signature(func), type_hints


@cache
def build_builtin_tool_spec_json(func: Callable) -> str:
    pydantic_model = convert_function_to_pydantic_model(func, get_builtin_function_introspection(func))
    spec = convert_pydantic_model_to_openai_function_spec(pydantic_model)
    return JSONCodec.dumps(clean_openai_tool_schema(spec))


def get_builtin_tool_spec(func: Callable) -> dict:
    # callers mutate the spec, so parse a fresh copy out of the cached JSON
    return JSONCodec.loads(build_builtin_tool_spec_json(func))


def get_functions_from_tool(tool: object) -> list[Callable]:
    return [
        getattr(tool, func)
        for func in dir(tool)
        if callable(getattr(tool, func))  # checks if the attribute is callable (a method or function).
        and not func.startswith('_')  # filters out internal methods (starting with _) and special (dunder) methods.
        and not inspect.isclass(
            getattr(tool, func)
        )  # ensures that the callable is not a class itself, just a method or function.
    ]


def get_tool_specs(tool_module: object) -> list[dict]:
    function_models = map(convert_function_to_pydantic_model, get_functions_from_tool(tool_module))

    specs = [
        clean_openai_tool_schema(convert_pydantic_model_to_openai_function_spec(function_model))
        for function_model in function_models
    ]

    return specs
