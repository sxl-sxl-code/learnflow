"""区分 fixture 材料代号、资源 ID 与概念 ID，统一生成和执行时的引用绑定。"""
from uuid import UUID


def normalize_generated_references(case, catalog):
    """新题只把该 fixture 已知的材料代号改成 $resource，不猜测任何未知 ID。"""
    fixture = catalog.fixtures.get(case.get('fixture', 'standard'))
    if fixture is None:
        return case
    material_id = catalog.materials[fixture.material].id
    case = {**case, 'expected_tools': [{**tool, 'arguments': dict(tool.get('arguments', {}))}
                                      for tool in case.get('expected_tools', [])]}
    for tool in case['expected_tools']:
        if tool['arguments'].get('resource_id') == material_id:
            tool['arguments']['resource_id'] = '$resource'
    if isinstance(case.get('argument_criteria'), str):
        case['argument_criteria'] = case['argument_criteria'].replace(material_id, '$resource')
    return case


def validate_reference_types(case, catalog):
    """关键字段不能交叉使用占位符；非占位符须为 UUID，兼容旧题已知的材料代号。"""
    fixture = catalog.fixtures[case.fixture]
    material_id = catalog.materials[fixture.material].id
    from app.evaluation.fixtures import stable_id
    for tool in case.expected_tools:
        for field, token in [('resource_id', '$resource'), ('concept_id', '$concept')]:
            value = tool.arguments.get(field)
            if value is None or value == token or (field == 'resource_id' and value == material_id):
                continue
            try:
                UUID(value)
            except (ValueError, TypeError, AttributeError):
                raise ValueError(f'{case.case_id}: {field} must use {token} or a UUID; material IDs are not database IDs') from None
            other_kind = 'concept' if field == 'resource_id' else 'resource'
            if value == stable_id(material_id + other_kind):
                raise ValueError(f'{case.case_id}: {field} references a {other_kind} ID; use {token}')

