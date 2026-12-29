# idf-ci docs

1. Install dependencies

    ```sh
    pip install '.[doc]'
    ```

2. Build

    ```sh
    sphinx-build docs/en docs/en/_build
    ```

3. Run for example using python `http_server`

    ```sh
    python -m http.server -d docs/en/_build
    ```
