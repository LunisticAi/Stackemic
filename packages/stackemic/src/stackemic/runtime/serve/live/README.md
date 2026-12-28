# Runtime Serve Live

Owns live runtime behavior that is registered during boot and acts after the app is running.

- `hotswaps.py` manages runtime hotswap behavior for factory artefacts.
- `watchers.py` owns watcher registration and event delivery to `@watch` methods; HTTP watchers are read handles.
- `factory_refresh.py` refreshes one refreshable Factory's surfaces in a running application (`app.factories`).
