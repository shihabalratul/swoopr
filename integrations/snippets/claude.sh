#!/bin/sh
claude mcp add --transport stdio --scope user swoopr -- "$(command -v swoopr)" mcp
