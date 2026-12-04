# app/ontology/dto.py
"""
Data transfer objects for the ontology sync pipeline.

These decouple RdfModelBuilder / TurtleSerializer / FusekiClient from the
SQLAlchemy ORM models - the builder only ever sees plain dataclasses.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class StoreyDTO:
    id: uuid.UUID
    global_id: str
    name: str | None
    elevation: float | None


@dataclass(frozen=True)
class SpaceDTO:
    id: uuid.UUID
    global_id: str
    name: str | None
    area: float | None
    volume: float | None
    storey_id: uuid.UUID | None


@dataclass(frozen=True)
class BimDatasetDTO:
    bim_dataset_id: uuid.UUID
    dataset_id: uuid.UUID
    filename: str
    format: str
    status: str | None
    created_at: datetime | None
    size_bytes: int | None
    storeys: list[StoreyDTO] = field(default_factory=list)
    spaces: list[SpaceDTO] = field(default_factory=list)


@dataclass(frozen=True)
class SimulationVariableDTO:
    id: uuid.UUID
    variable_id: str
    variable_name: str
    unit: str | None
    frequency: str | None
    key: str | None
    space_global_id: str | None


@dataclass(frozen=True)
class SimulationDatasetDTO:
    simulation_dataset_id: uuid.UUID
    dataset_id: uuid.UUID
    filename: str
    format: str
    status: str | None
    created_at: datetime | None
    size_bytes: int | None
    bim_dataset_id: uuid.UUID | None = None
    variables: list[SimulationVariableDTO] = field(default_factory=list)


@dataclass(frozen=True)
class SensorObservationTypeDTO:
    id: uuid.UUID
    label: str
    unit: str | None


@dataclass(frozen=True)
class SensorDTO:
    id: uuid.UUID
    external_id: str
    name: str
    # At most one of the two links is set.
    bim_dataset_id: uuid.UUID | None
    modular_component_id: uuid.UUID | None
    # Only the types the sensor has recorded values for.
    observation_types: list[SensorObservationTypeDTO] = field(default_factory=list)


@dataclass(frozen=True)
class ModularComponentDTO:
    id: uuid.UUID
    name: str
    # FacadeElement / InteriorWall / FloorCovering, same names as the leco: subclasses
    component_class: str
    # Building the component is placed in, if any
    bim_dataset_id: uuid.UUID | None


@dataclass(frozen=True)
class SyncResult:
    # bim_dataset_id, simulation_dataset_id, sensor id or component id, depending on what was synced
    source_id: uuid.UUID
    # None for sensors and components: they have no datasets row
    dataset_id: uuid.UUID | None
    graph_uri: str
    success: bool
    triple_count: int
    synced_at: datetime | None
    error: str | None
