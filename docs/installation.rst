Installation
============

User Installation
-----------------

As a user, install from pypi:

.. code-block:: shell

    $ pip install sdc-download

Or ``conda-forge``:

.. code-block:: shell

    $ mamba install -c conda-forge sdc-download



Developer Setup
---------------

As a developer, clone the repository, create a virtual environment
and then install the package in development mode:

.. code-block:: shell

   $ git clone git@gitlab.cta-observatory.org:cta-computing/suss/sdc-portal/sdc-download
   $ cd sdc-download
   $ python -m venv venv
   $ source venv/bin/activate
   $ pip install -e .[test,doc,dev]

The same also works with conda, create a conda env instead of a venv above.
