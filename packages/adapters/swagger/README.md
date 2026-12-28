# Stackemic Swagger Adapter

Swagger UI adapter for Stackemic runtime OpenAPI surfaces.

Install it with `python -m pip install stackemic-swagger`.

```python
from stackemic.adapters.swagger import SwaggerAdapter
```

Register `SwaggerAdapter()` in a `Stackemic` application's explicit adapter
list to expose interactive documentation for the runtime's generated OpenAPI
contract.

Project documentation: <https://github.com/LunisticAi/Stackemic/tree/main/docs>
