# Jailmaker Docs

Anything described on this page is completely optional. You do NOT need to do any of this in order to start using Jailmaker.

## User Management
The root user (also known as the superuser or su) can access any file, make system changes, and lots of room for security vulnerabilities.
For this reason you should aspire to run services as a non-root user.

### Create a non-root user
`useradd USERNAME`

Where username can be anything, but should reflect the service/Jail's name for diagnostic.

Then a password should be created as some commands require a non-blank password to be inserted:
`passwd USERNAME`

If you want the ability to run commands as root, add the user to the sudo group:

```sh
usermod -aG sudo USERNAME
```

This WILL require a non-blank password, and any command run with sudo will be run as root not as the user. But it saves time compared to switching users to root to install/change things then switching back.

### Create a non-root user using cloud-init

Rather than do all this manually, you may also automatically create the user using [cloud-init](https://cloud-init.io/) when creating a new Jail. Some of the folders in the [templates directory](./templates) contain a `config-cloud` template that can be used as a starting point and as a reference. [cloud-init - All cloud config exmaples](https://docs.cloud-init.io/en/latest/reference/examples.html#including-users-and-groups) contains additional information and more detailed examples that can help with this.

### Switch to user

```sh
su -l USERNAME
```

### Put a password on Root

While logged in as root run `passwd`.

## Common Tweaks

The following commands can be handled automatically when creating a new Jail using the `initial_setup` or `cloud_init` config options. For example, with a **cloud-config**, you can use the `package_update` module to [update the apt data on first boot](https://docs.cloud-init.io/en/latest/reference/examples.html#update-apt-database-on-first-boot). You may also use the `packages` module to [install arbitrary packages on first boot](https://docs.cloud-init.io/en/latest/reference/examples.html#install-arbitrary-packages). But the commands can also be manually executed anytime once the Jail has been created and is up and running.

### Update repository list 

```sh
sudo apt update
```

### Install common services 

```sh
sudo apt install nano wget curl git
```

### Set Static IP

See [Networking](./network.md)

### Colorized Bash prompt

To visually distinguish between a root shell inside the Jail and a root shell outside the Jail, it's possible to colorize the shell prompt. When using a Debian Jail with the Bash shell, you may run the following command **inside the Jail** to get a yellow prompt inside the Jail (will be activated the next time you run `./jlmkr.py shell myjail`):

```bash
echo "PS1='${debian_chroot:+($debian_chroot)}\[\033[01;33m\]\u@\h\[\033[00m\]:\[\033[01;34m\]\w\[\033[00m\]\$ '" >> ~/.bashrc
```

### Install Docker

It's advised to use the [Docker config template](../templates/docker/README.md). But you can install it manually like this as well:

```sh
apt install curl && cd /tmp && curl -fsSL https://get.docker.com -o get-docker.sh && sudo sh get-docker.sh && cd ~ && docker
```
