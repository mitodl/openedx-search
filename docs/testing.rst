.. _chapter-testing:

Testing
#######

openedx-search has an assortment of test cases and code quality
checks to catch potential problems during development.  To run them all:

.. code-block:: bash

    $ make validate

To run just the unit tests:

.. code-block:: bash

    $ make test

To run just the unit tests and check diff coverage

.. code-block:: bash

    $ make diff_cover

To run just the code quality checks:

.. code-block:: bash

    $ make quality

To fix lint and formatting issues automatically, which rewrites files in place:

.. code-block:: bash

    $ make format

To run the unit tests under every supported Django version, plus the code
quality, PII annotation and documentation checks, as CI does:

.. code-block:: bash

    $ make test-all

Conformance suite
*****************

``tests/conformance`` runs every adapter against a live engine through the
public API and the adapter contract: reconcile, writes and deletes, filters
and paging, the rebuild lifecycle, and minted credentials queried over HTTP the
way a browser uses them. Each test creates its own uniquely named index and
drops everything the adapter created for it afterwards, whether it passed or
not. An engine without a configured connection is skipped, so ``make test``
works without one.

Start the engines on spare ports. The keys are throwaway values:

.. code-block:: bash

    $ docker run -d --rm --name conformance-typesense -p 18108:8108 \
        -e TYPESENSE_API_KEY=conformance-typesense-key -e TYPESENSE_DATA_DIR=/tmp \
        typesense/typesense:30.2
    $ docker run -d --rm --name conformance-meilisearch -p 17700:7700 \
        -e MEILI_MASTER_KEY=conformance-meilisearch-master-key \
        getmeili/meilisearch:v1.56.2

Then point the suite at them and run it:

.. code-block:: bash

    $ export OPENEDX_SEARCH_TEST_TYPESENSE_URL=http://localhost:18108
    $ export OPENEDX_SEARCH_TEST_TYPESENSE_API_KEY=conformance-typesense-key
    $ export OPENEDX_SEARCH_TEST_MEILISEARCH_URL=http://localhost:17700
    $ export OPENEDX_SEARCH_TEST_MEILISEARCH_API_KEY=conformance-meilisearch-master-key
    $ uv run pytest tests/conformance

The key must be the Typesense admin key or the Meilisearch master key: the suite
creates the search-only parent key a deployment would provision for minted
credentials, and deletes it when the session ends. CI runs the same images as
service containers for the Django test environments.

To generate and open an HTML report of how much of the code is covered by
test cases:

.. code-block:: bash

    $ make coverage
