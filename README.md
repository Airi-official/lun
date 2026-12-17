# lun

LunBOT scripting language, async runtime, CLI, and Discord Components V2 plugin.

## Install

```bash
# Core runtime only (Python stdlib)
pip install "git+[https://github.com/Airi-official/lun.git](https://github.com/Airi-official/lun.git)"

# With Discord bot support (discord.py + aiohttp + python-dotenv)
pip install "lun[discord] @ git+[https://github.com/Airi-official/lun.git](https://github.com/Airi-official/lun.git)"

# Pin to release tag v2.2.0
pip install "lun[discord] @ git+[https://github.com/Airi-official/lun.git@v2.2.0](https://github.com/Airi-official/lun.git@v2.2.0)"

# Update to the latest commit
pip install --upgrade --force-reinstall "lun[discord] @ git+[https://github.com/Airi-official/lun.git](https://github.com/Airi-official/lun.git)"
```

## Quick Start (CLI)

```bash
lun doctor
lun init bot.lun --template bot --env
lun check bot.lun
lun run bot.lun --watch
lun plugins
```

## Use as a `discord.py` Plugin

```python
import discord
from discord.ext import commands
import lun

class MyBot(commands.Bot):
    async def setup_hook(self):
        await lun.attach_to_bot(self, "plugins/welcome.lun")
        await self.tree.sync()

intents = discord.Intents.default()
bot = MyBot(command_prefix="!", intents=intents)
```

## Build an External Plugin

Add an entry point in your plugin's `pyproject.toml`:

```toml
[project.entry-points."lun.plugins"]
hello = "lun_hello:build_module"
```

Then expose a callable returning a dict of functions/values, and users can load it with `use hello` inside `.lun` scripts.
