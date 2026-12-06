import json
import re
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from app.harness.exceptions import ToolError

# Provider-compatible subset. Reject unfamiliar constraints rather than deleting them.
KEYWORDS = {'type', 'properties', 'required', 'additionalProperties', 'description', 'title',
    'items', 'enum', 'const', 'default', 'anyOf', 'oneOf', 'allOf', 'minLength', 'maxLength',
    'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'multipleOf',
    'minItems', 'maxItems', 'uniqueItems', 'pattern', 'minProperties', 'maxProperties'}
SUSPICIOUS = re.compile(r'ignore\s+(all\s+|previous\s+|prior\s+)?instructions|system\s+prompt|exfiltrat|send\s+.*(?:token|secret)|override\s+.*(?:policy|instruction)', re.I)


def validate_definition(tool):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', tool.name):
        raise ToolError('mcp_schema_incompatible')
    description = tool.description or ''
    schema = tool.inputSchema
    if len(description) > 2000 or len(json.dumps(schema)) > 16000 or SUSPICIOUS.search(description) or SUSPICIOUS.search(json.dumps(schema)):
        raise ToolError('mcp_schema_incompatible')
    def walk(node, depth=0):
        if depth > 16 or not isinstance(node, (dict, bool)):
            raise ToolError('mcp_schema_incompatible')
        if isinstance(node, bool):
            return
        if set(node) - KEYWORDS or SUSPICIOUS.search(str(node.get('description', ''))):
            raise ToolError('mcp_schema_incompatible')
        for child in node.get('properties', {}).values():
            walk(child, depth+1)
        for key in ('items', 'additionalProperties'):
            if key in node:
                walk(node[key], depth+1)
        for key in ('anyOf', 'oneOf', 'allOf'):
            for child in node.get(key, []):
                walk(child, depth+1)
    try:
        Draft202012Validator.check_schema(schema)
        walk(schema)
        if schema.get('type') != 'object':
            raise ToolError('mcp_schema_incompatible')
    except (SchemaError, TypeError, AttributeError, ValueError):
        raise ToolError('mcp_schema_incompatible') from None
    return schema


def validate_arguments(schema, args):
    def identity(value):
        if isinstance(value, dict):
            return any(k in {'user_id', 'role', 'owner_user_id'} or identity(v) for k, v in value.items())
        return isinstance(value, list) and any(identity(v) for v in value)
    if not isinstance(args, dict) or identity(args) or not Draft202012Validator(schema).is_valid(args):
        raise ToolError('invalid_arguments')
    return args
