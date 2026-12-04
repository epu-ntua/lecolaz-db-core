# app/ontology/config.py

from app.core.config import settings


def build_graph_uri(bim_dataset_id) -> str:
    """https://w3id.org/lecolaz/graph/bim/{bim_dataset_id}"""
    return f"{settings.LECO_NAMESPACE}graph/bim/{bim_dataset_id}"


def build_simulation_graph_uri(simulation_dataset_id) -> str:
    """https://w3id.org/lecolaz/graph/simulation/{simulation_dataset_id}"""
    return f"{settings.LECO_NAMESPACE}graph/simulation/{simulation_dataset_id}"


def build_sensor_graph_uri(sensor_id) -> str:
    """https://w3id.org/lecolaz/graph/sensor/{sensor_id}"""
    return f"{settings.LECO_NAMESPACE}graph/sensor/{sensor_id}"


def build_component_graph_uri(component_id) -> str:
    """https://w3id.org/lecolaz/graph/component/{component_id}"""
    return f"{settings.LECO_NAMESPACE}graph/component/{component_id}"


def build_schema_graph_uri() -> str:
    """https://w3id.org/lecolaz/graph/schema (same graph as SCHEMA_GRAPH in infra/compose*.yaml)"""
    return f"{settings.LECO_NAMESPACE}graph/schema"
