# Debian K3s Jail Template

## Setup

Check out the [config-default](./config-default) or [config-cloud](./config-cloud) template files. You may provide it when asked during `./jlmkr.py create`.

If you have the template file stored on your NAS, and if you'd like to use the **default** config, you may provide it directly by running `./jlmkr.py create --start --config /mnt/tank/path/to/k3s/config-default myk3sjail`.

If you'd like to use the **cloud-init** config, you may provide it directly by running `./jlmkr.py create --start --config /mnt/tank/path/to/k3s/config-cloud myk3sjail`.