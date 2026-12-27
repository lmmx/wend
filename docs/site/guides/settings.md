---
description: "Keep an application's paths in one place, and fill them in at startup from a settings object, a test's temporary directory, or the user's home and cache directories."
---

# Configure an application's paths

An application has a config file, some models and a cache. In production they live under `/srv/app`, on a laptop under your home directory, and in
a test under a temporary one. If each part of the program works out its own paths, a test has to find and replace all of them.

Here the paths are declared once, at the top of a module, with the location left open. The location comes in at startup, from whatever holds
your settings. wend reads nothing from the environment until you ask, so importing the module gives the same paths everywhere, and a test can
supply its own.

This guide needs Python 3.14 and wend. One section also uses Pydantic ([Installation](../getting-started/installation.md#extras)).
Run the examples in order.

## Declare the paths, and the usual values

```python
from wend import Param, Segment, T

root = Param("root")
env = Segment("env", choices={"dev", "prod"}, default="dev")
version = Param("version", type=int, default=1)

CONFIG = root / "config" / T(t"{env}.toml")
MODEL = root / "models" / T(t"v{version}") / Param("model")
```

Most of the time the environment is `dev` and the version is 1. Those are *defaults*: they are used when nothing else is given.

```pycon
>>> CONFIG.render(root="/srv/app")
'/srv/app/config/dev.toml'
>>> CONFIG.render(root="/srv/app", env="prod")
'/srv/app/config/prod.toml'
>>> MODEL.defaults
{'version': 1}
>>> sorted(MODEL.required_params())
['model', 'root']
```

`required_params` lists what has no default, so it is what your settings must supply.

## Fill them in from your settings

You probably have a settings object already. If its fields have the names of the gaps, pass it as it is:

```python
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Settings:
    root: Path
    env: str = "prod"
    workers: int = 4
```

```pycon
>>> settings = Settings(Path("/srv/app"))
>>> CONFIG.resolve(settings)
PosixPath('/srv/app/config/prod.toml')
```

Its `env` is `prod`, and that wins over the default. `workers` isn't part of any path, and is ignored. To see what an object
provides, use [`bindings`][wend.bindings]:

```pycon
>>> from wend import bindings
>>> bindings(settings)
{'root': PosixPath('/srv/app'), 'env': 'prod', 'workers': 4}
```

For one call you can override a field with a keyword:

```pycon
>>> CONFIG.render(settings, env="dev")
'/srv/app/config/dev.toml'
>>> bindings(settings, env="dev")
{'root': PosixPath('/srv/app'), 'env': 'dev', 'workers': 4}
```

A named tuple works in the same way, as does an attrs class or any object with plain attributes:

```python
from typing import NamedTuple


class Job(NamedTuple):
    root: str
    model: str
    version: int = 2
```

```pycon
>>> MODEL.render(Job("/srv/app", "bert"))
'/srv/app/models/v2/bert'
```

If your settings come straight from environment variables, they are all text, and a `version` of `"2"` is refused where `type=int` was declared. Convert it
first, or let a settings library such as Pydantic do that.

### A Pydantic model that knows its own paths

A Pydantic model provides its fields, and not its properties or computed fields. So a computed field can make a path from the model it
belongs to, without asking for its own value along the way:

```python
from pydantic import BaseModel, computed_field


class AppSettings(BaseModel):
    root: Path
    env: str = "dev"

    @computed_field
    @property
    def config(self) -> Path:
        return CONFIG.resolve(self)
```

```pycon
>>> app = AppSettings(root="/srv/app")
>>> app.config
PosixPath('/srv/app/config/dev.toml')
>>> bindings(app)
{'root': PosixPath('/srv/app'), 'env': 'dev'}
```

### If you pass a path by mistake

It is easy to write `render("/srv/app")`, meaning the root. wend asks for names, so that it never has to guess which gap you meant:

```pycon
>>> CONFIG.render("/srv/app")
Traceback (most recent call last):
  ...
TypeError: Cannot take bindings from '/srv/app': bind a path by name, e.g. render(root=path), or pass a mapping
```

## Begin from the user's own directories {#start-from-a-standard-directory}

A tool that people install shouldn't write to `/srv`. On Linux, a cache belongs under `$XDG_CACHE_HOME`, or `~/.cache` if that isn't set. There are
similar places for config and data. [`wend.anchors`][wend.anchors] has a gap for each, named after its environment variable.
[`under`][wend.PathExpr.under] places a relative path below another, so this puts `models/…` in the application's own cache:

```pycon
>>> from wend import P
>>> from wend.anchors import CWD, HOME, XDG
>>> models = (P("models") / Param("model")).under(XDG.CACHE_HOME / "myapp")
>>> models
PathExpr('{XDG_CACHE_HOME}/myapp/models/{model}')
>>> HOME / ".myapp.toml"
PathExpr('{HOME}/.myapp.toml')
```

They are still gaps. A test fills one in with a temporary directory, and never touches the real one:

```pycon
>>> models.render(XDG_CACHE_HOME="/tmp/test-cache", model="bert")
'/tmp/test-cache/myapp/models/bert'
>>> models.render(XDG_CACHE_HOME="cache", model="bert")
Traceback (most recent call last):
  ...
wend.errors.InvalidBindingError: XDG_CACHE_HOME='cache' must be an absolute path
```

In the application, [`anchors.bindings`][wend.anchors.bindings] reads the environment, at the moment you call it. Here it is given
a made-up environment, so you can see what it does with one:

```pycon
>>> from wend import anchors
>>> here = anchors.bindings({"HOME": "/home/ada"})
>>> for name, value in here.items():
...     if name != "CWD":
...         print(name, value)
HOME /home/ada
XDG_CONFIG_HOME /home/ada/.config
XDG_DATA_HOME /home/ada/.local/share
XDG_STATE_HOME /home/ada/.local/state
XDG_CACHE_HOME /home/ada/.cache
>>> models.render(here, model="bert")
'/home/ada/.cache/myapp/models/bert'
```

An XDG variable is used if it is an absolute path. If it is missing, empty or relative, the standard says to use the usual place under
the home directory:

```pycon
>>> models.render(
...     anchors.bindings({"HOME": "/home/ada", "XDG_CACHE_HOME": "/var/cache/ada"}),
...     model="bert",
... )
'/var/cache/ada/myapp/models/bert'
>>> models.render(
...     anchors.bindings({"HOME": "/home/ada", "XDG_CACHE_HOME": "cache"}), model="bert"
... )
'/home/ada/.cache/myapp/models/bert'
>>> import os
>>> anchors.bindings()["CWD"] == os.getcwd()
True
```

With no argument it reads `os.environ`, and asks the system for the home directory if `$HOME` isn't set. `CWD` is the current directory at that
moment.

These follow the XDG standard everywhere, macOS included. For a platform's own habits, such as `~/Library/Caches`, fill the gap with the
directory that a library like platformdirs gives you.

A path under an anchor can be read back like any other:

```pycon
>>> models.match("/home/ada/.cache/myapp/models/bert")
Match('/home/ada/.cache/myapp/models/bert', {'XDG_CACHE_HOME': '/home/ada/.cache', 'model': 'bert'})
```

## Where this leads

- [Check the paths in a Pydantic model](../integrations/pydantic.md): when the settings themselves contain paths.
- [What a value may do to a path](../concepts/parameters.md#defaults): why a default is used for writing and never for reading.
- API reference: [`wend.bindings`][wend.bindings], [`PathExpr.defaults`][wend.PathExpr.defaults],
  [`wend.anchors`][wend.anchors]. The rules are in SEMANTICS.md
  [§3.1](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#31-defaults) and
  [§3.2](https://github.com/lmmx/wend/blob/master/docs/SEMANTICS.md#32-environments).
