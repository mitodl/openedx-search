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

To generate and open an HTML report of how much of the code is covered by
test cases:

.. code-block:: bash

    $ make coverage
