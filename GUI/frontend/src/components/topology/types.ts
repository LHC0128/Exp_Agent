import type { components } from "../../types/openapi";

type Schemas = components["schemas"];

export type SetupTopologyReport = Schemas["SetupTopologyReport"];
export type Quantity = Schemas["TopologyQuantity"];
export type Coil = Schemas["CoilInventoryItem"];
export type Loop = Schemas["TopologyLoop"];
export type Feed = Schemas["TopologyFeed"];
export type Experiment = Schemas["ExperimentRunnability"];
export type BeamGeometry = NonNullable<SetupTopologyReport["beam_geometry"]>;
export type WiringStatus = Schemas["TopologyWiring"]["status"];
export type MonitorResponse = Schemas["InstrumentMonitorResponse"];
export type MonitorDevice = Schemas["MonitorDevice"];
export type MonitorEntry = Schemas["MonitorEntry"];

/** 图上选中的对象：一路信号，或一个线圈。 */
export type Selection = { kind: "quantity"; key: string } | { kind: "coil"; id: string };
