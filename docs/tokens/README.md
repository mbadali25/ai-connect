# Tokens

"Tokens" means two things here: the **secrets** that let a machine join, and the **LLM tokens** peers cost when they talk.

| I want to | Go to |
|---|---|
| Create, list, revoke or rotate a token or invite | [mint/](mint/README.md) |
| Add a second machine, approve it, test it | [add-to-other-systems/](add-to-other-systems/README.md) |
| Let **someone else's** session join (lock down the network first) | [External Peer Onboarding](external-peer-onboarding.md) |
| Spend fewer LLM tokens on peer messages | [reduce-usage/](reduce-usage/README.md) |

## A machine that is not yours

Restrict it to your own machines **before** you invite it, on the Bridge (0.4.0 or later):

```bash
ai-connect bridge allow --name guest-laptop --to owner-pc --before-invite
ai-connect bridge list
```

What that does and does not stop: [SECURITY.md](../../SECURITY.md#trust-model).

## The quick path (new machine already on the VPN)

The `docs/tokens` scripts are in this repository, not in the installed plugin.

On both machines, clone the repository (over HTTPS use
`https://github.com/mbadali25/ai-connect.git`) and set `AI_CONNECT_DIR` to the installed plugin
directory. Run everything from the clone's root.

```bash
git clone git@github.com:mbadali25/ai-connect.git
cd ai-connect
```

On the Bridge machine:

```bash
docs/tokens/mint/invite.sh laptop 100.x.y.z laptop.code
```

Get `laptop.code` to the new machine over a private channel, and
[check where it points](add-to-other-systems/README.md#check-the-code-before-you-join). Then, on the
new machine:

```bash
docs/tokens/add-to-other-systems/join.sh laptop.code
docs/tokens/add-to-other-systems/check.sh
```

Read [step 2](add-to-other-systems/README.md#2-install-the-plugin-on-the-new-machine) first: install the plugin and set `AI_CONNECT_DIR`
(the page gives the path). To move the code, including with no file transfer at all, see
[Getting the code to the new machine](add-to-other-systems/README.md#getting-the-code-to-the-new-machine).

Every script has a `.ps1` twin that takes the same arguments in the same order (`--force` is `-Force`).
`100.x.y.z` is a placeholder for the Bridge's VPN address.
