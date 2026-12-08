# Bundled YouTube skills

The `yt-*` folders here come from
[Jakeschincariol/youtube-agent-skill](https://github.com/Jakeschincariol/youtube-agent-skill),
released under the MIT licence (see `LICENSE-youtube-agent-skill`).

They are used in two ways:

- `ytagent/skills.py` loads `SKILL.md` bodies as playbooks for drafting and exposes the
  bundled stdlib tools through `ytagent skill run ...` and the agent tool registry.
- `ytagent voice --init` copies `templates/voice.md` to the voice profile read by every draft.

Upstream tools never touch the network and have no third-party dependencies.
