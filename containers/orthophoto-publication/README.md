# App 1 orthophoto publication runtime

The publication worker has its own Python 3.11 geospatial environment. It does not depend on the App 2 virtual environment or replace the App 1 upload runtime.

Build from the repository root in an authorized build environment:

```sh
apptainer build --fakeroot /absolute/path/to/orthophoto-publication.sif containers/orthophoto-publication/orthophoto-publication.def
```

Use a new output path; never overwrite an image in use. Run the publication regression tests against the resulting SIF:

```sh
apptainer exec --cleanenv /absolute/path/to/orthophoto-publication.sif python -m unittest discover -s tests -p '*orthophoto_publication.py' -v
```

Direct dependency versions match the previously validated Atlas geospatial environment. The base tag and transitive dependencies are not yet digest-locked; record the built image SHA-256 and package inventory for development validation. Production image build, immutable references and deployment are separate release-engineering work.

The runtime contains dependencies only. Publication code is executed from the checked-out App 1 revision. No secrets or flight data are built into the image. On Atlas, use the approved development partition for initial worker validation because MongoDB connectivity has been verified there; do not assume compute-node connectivity.
