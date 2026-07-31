# Debian Docker Jail Template

## Setup

Check out the [config-default](./config-default) or [config-cloud](./config-cloud) template files. You may provide it when asked during `./jlmkr.py create`.

If you have the template file stored on your NAS, and if you'd like to use the **default** config, you may provide it directly by running `./jlmkr.py create --start --config /mnt/tank/path/to/docker/config-default mydockerjail`.

If you'd like to use the **cloud-init** config, you may provide it directly by running `./jlmkr.py create --start --config /mnt/tank/path/to/docker/config-cloud mydockerjail`.

If you want the `nvidia-container-toolkit` to be installed, ensure you set `gpu_passthrough_nvidia=1` when creating the Jail.