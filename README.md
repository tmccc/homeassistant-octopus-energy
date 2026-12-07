# Home Assistant Octopus Energy

> This is an independently maintained fork of [BottlecapDave’s Home Assistant Octopus Energy](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy), based on v19.3.0. It uses the same `octopus_energy` domain so existing account entries, entities and history can carry over. Marketplace allows only one repository to manage that domain at a time. Report fork issues in [this repository](https://github.com/tmccc/homeassistant-octopus-energy/issues).

![installation_badge](https://img.shields.io/badge/dynamic/json?color=41BDF5&logo=home-assistant&label=integration%20usage&suffix=%20installs&cacheSeconds=15600&url=https://analytics.home-assistant.io/custom_integrations.json&query=$.octopus_energy.total) [![](https://img.shields.io/static/v1?label=Sponsor&message=%E2%9D%A4&logo=GitHub&color=%23fe8e86)](https://github.com/sponsors/bottlecapdave)
- [Home Assistant Octopus Energy](#home-assistant-octopus-energy)
  - [Features](#features)
  - [How to install](#how-to-install)
    - [HACS](#hacs)
    - [Manual](#manual)
  - [How to setup](#how-to-setup)
  - [Docs](#docs)
  - [FAQ](#faq)
  - [Sponsorship](#sponsorship)

Custom component built from the ground up to bring your Octopus Energy details into Home Assistant to help you towards a more energy efficient (and or cheaper) home. This integration is built against the API provided by Octopus Energy UK and has not been tested for any other countries. 

This integration is in no way affiliated with Octopus Energy.

If you find this useful and are planning on moving to Octopus Energy, why not use my [referral link](https://share.octopus.energy/gray-jade-372)?

## Features

Below are the main features of the integration

* [Electricity](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/electricity/) and [gas](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/gas/) meter support including consumption data and rate information
* [Custom sensor support for tracking costs of other entities](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/cost_tracker)
* [Custom sensor support for comparing to other tariffs](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/tariff_comparison)
* [Octopus Home mini support](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/account/#home-mini)
* [Intelligent tariff settings support](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/intelligent/)
* [Saving sessions support](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/octoplus/#saving-sessions)
* [Wheel of fortune support](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/wheel_of_fortune/)
* [Heat Pump support](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/entities/heat_pump)
* [UK customer API actions](./_docs/services.md#octopus-energy-uk-customer-api) for REST and GraphQL, with dedicated billing, electricity meter status and smart-meter preference actions
* [Manual refresh of loaded account data](./_docs/services.md#octopus_energyrefresh_all_data) without clearing caches or restarting Home Assistant

## How to install

There are multiple ways of installing the integration. Once you've installed the integration, you'll need to [setup your account](#how-to-setup) before you can use the integration.

### HACS

[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)

This fork can be installed as a custom repository in HACS or Home Assistant Marketplace.

* [Add the fork repository](https://my.home-assistant.io/redirect/hacs_repository/?owner=tmccc&repository=homeassistant-octopus-energy&category=integration) to your HACS installation
* Click `Download`

### Manual

Use the latest [published release of the fork](https://github.com/tmccc/homeassistant-octopus-energy/releases). Each release increments its numerical version so Marketplace and HACS can detect it.

To install, place the contents of `custom_components` into the `<config directory>/custom_components` folder of your Home Assistant installation. Once installed, don't forget to restart your home assistant instance for the integration to be picked up.

## How to setup

Please follow the [setup guide](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/account) to setup your initial account. This guide details the configuration, along with the sensors that will be available to you.

## Docs

See the [fork's action reference](./_docs/services.md) and [integration documentation](./_docs/index.md).

## FAQ

Check the [FAQ](./_docs/faq.md). Report bugs and feature requests for the fork through [its issue templates](https://github.com/tmccc/homeassistant-octopus-energy/issues/new/choose).

## Sponsorship

If you are enjoying the integration, why not use my [referral link](https://share.octopus.energy/gray-jade-372) if you're not already a part of Octopus Energy, or if possible, make a one off or monthly [GitHub sponsorship](https://github.com/sponsors/bottlecapdave).
