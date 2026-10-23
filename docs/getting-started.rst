Getting started
===============

Install the CLI
---------------

Install `uv <https://docs.astral.sh/uv/getting-started/installation/>`_
0.13.5 or newer, then install the CLI from PyPI:

.. code-block:: shell

    uv tool install --python 3.12 ctao-sdc-download

This installs ``sdc-download`` in its own environment, so you do not need to
create a Python project or activate a virtual environment. uv uses Python 3.12,
downloading it if needed; the package supports Python 3.12 and newer.

If your shell cannot find ``sdc-download``, run the following command and restart
your terminal:

.. code-block:: shell

    uv tool update-shell

Run the CLI
-----------

Display the available options and check the installed version:

.. code-block:: shell

    sdc-download --help
    sdc-download --version

Running ``sdc-download`` without arguments also displays help. The current CLI
provides help and version output; manifest loading, authentication, and file
downloads are not available yet.
