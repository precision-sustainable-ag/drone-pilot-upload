# App 1 orthophoto publication runtime

The publication worker has its own Python 3.11 geospatial environment. It does not depend on the App 2 virtual environment or replace the App 1 upload runtime.

Build from the repository root in an authorized build environment:

```sh
env -u APPTAINER_BIND apptainer build --fakeroot /absolute/path/to/orthophoto-publication.sif containers/orthophoto-publication/orthophoto-publication.def
```

On Atlas, the module/session environment supplies `/project/`, `/90daydata/`, `/reference/` and `/local/scratch/` through `APPTAINER_BIND`. These mounts are not needed during image construction and their destinations may be missing in a writable base image. Remove the variable for the build invocation only; retain the normal runtime bindings. Do not change the system configuration or shell environment permanently.

The build at revision `3650fe5` succeeded on Atlas with Apptainer 1.4.3 and `env -u APPTAINER_BIND` (120.18 seconds, 382 MiB). All 14 publication regression tests passed in that SIF. Its SHA-256 is `7e2d688b706d62c22f9ac620ca6e9b94b06fdb9e76e01e04b2d14173a9daf567`. That build included an extra `/project` directory created by `%setup`; the simplified definition removes that workaround and should be validated at the next build.

Use a new output path; never overwrite an image in use. Run the publication regression tests against the resulting SIF:

```sh
apptainer exec --cleanenv /absolute/path/to/orthophoto-publication.sif python -m unittest discover -s tests -p '*orthophoto_publication.py' -v
```

Direct dependency versions match the previously validated Atlas geospatial environment. The base tag and transitive dependencies are not yet digest-locked; record the built image SHA-256 and package inventory for development validation. Production image build, immutable references and deployment are separate release-engineering work.

The runtime contains dependencies only. Publication code is executed from the checked-out App 1 revision. No secrets or flight data are built into the image. On Atlas, use the approved development partition for initial worker validation because MongoDB connectivity has been verified there; do not assume compute-node connectivity.
