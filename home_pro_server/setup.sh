#!/bin/bash
set -eu

source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
install_dir=${1:-bottlecapdave_homeassistant_octopus_energy}

install -d "$install_dir"
install -m 0644 -- "$source_dir/oeha_server.py" "$install_dir/oeha_server.py"
install -m 0755 -- "$source_dir/start_server.sh" "$install_dir/start_server.sh"
