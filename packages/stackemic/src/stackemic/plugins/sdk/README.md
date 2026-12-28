# Plugin SDK

Defines the canonical plugin contract (`Plugin`, `PluginContext`, `PluginContribution`) and testing helpers for Stackemic plugins.


## SDK option model
Use `ConfiguredPlugin`, `ConfiguredRecord`, and `option(...)` for option defaults and validation. First-party plugin authoring does not use `@dataclass`.
