# Services

There are a few services available within this integration, which are detailed here.

## Octoplus

The following services are available if your account is enrolled into [Octoplus](./entities/octoplus.md).

### octopus_energy.join_octoplus_power_down_session_event

Service for joining a new power down session event. When used, it may take a couple of minutes for the other sensors to refresh the changes.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the target sensor whose configuration is to be updated. This should always point at the [power down events](./entities/octoplus.md#power-down-events) entity. |
| `data.event_code`      | `no`    | The code of the event to join |

This service supports an optional response. If the event is joined successfully, calling the service with `response_variable` (or `return_response: true` when using `hass.services.async_call`) will return `{"success": true}`. If the event cannot be joined (e.g. it no longer exists), the service call will fail and raise an error containing the reason, allowing the failure to be trapped in automations/scripts.

#### Automation Example

For an automation example, please refer to the available [blueprint](./blueprints.md#automatically-join-power-down-sessions).

### octopus_energy.join_octoplus_saving_session_event

!!! warning

    This service is superceded by [octopus_energy.join_octoplus_power_down_session_event](#octopus_energyjoin_octoplus_power_down_session_event) above. Prefer that service for new automations. See [this ADR](./architecture_decision_records/0004_rename_saving_sessions_free_electricity_sessions.md) for more information.

Service for joining a new saving session event. When used, it may take a couple of minutes for the other sensors to refresh the changes.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the target sensor whose configuration is to be updated. This should always point at the [saving session events](./entities/octoplus.md#saving-session-events) entity. |
| `data.event_code`      | `no`    | The code of the event to join |

This service supports an optional response. If the event is joined successfully, calling the service with `response_variable` (or `return_response: true` when using `hass.services.async_call`) will return `{"success": true}`. If the event cannot be joined (e.g. it no longer exists), the service call will fail and raise an error containing the reason, allowing the failure to be trapped in automations/scripts.

### octopus_energy.join_octoplus_weekend_happy_hour_event

Service for joining a new power up weekend happy hour session event. When used, it may take a couple of minutes for the other sensors to refresh the changes.

!!! info
    The [power up events](./entities/octoplus.md#power-up-session-events) entity is disabled by default, so it will need enabling before this service can be used. Targeting any other entity will raise an error naming the entity to use.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the target sensor whose configuration is to be updated. This should always point at the [power up events](./entities/octoplus.md#power-up-session-events) entity. |
| `data.event_code`      | `no`    | The code of the event to join |

This service supports an optional response. If the event is joined successfully, calling the service with `response_variable` (or `return_response: true` when using `hass.services.async_call`) will return `{"success": true}`. If the event cannot be joined (e.g. it no longer exists), the service call will fail and raise an error containing the reason, allowing the failure to be trapped in automations/scripts.

#### Automation Example

For an automation example, please refer to the available [blueprint](./blueprints.md#automatically-join-weekend-happy-hour-events).

### octopus_energy.redeem_octoplus_points_into_account_credit

Allows you to redeem a certain number of of Octoplus points and convert them into account credit.

!!! info
    This service is only available if you have signed up to Octoplus

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the Octoplus points that hold the points to be redeemed. This should always point at one of the [octoplus points sensor](./entities/octoplus.md#octoplus-points) entities. |
| `data.points_to_redeem`  | `no`     | The number of points to redeem. |

#### Automation Example

For automation examples, please refer to the available [blueprints](./blueprints.md#automatically-redeem-octoplus-points-for-account-credit).

## Wheel of fortune

### octopus_energy.spin_wheel_of_fortune

This service allows the user to perform a spin on the [wheel of fortune](./entities/wheel_of_fortune.md) that is awarded to users every month. No point letting them go to waste :)

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the wheel of fortune sensor that represents the type of spin to be made. This should always point at one of the [wheel of fortune sensors](./entities/wheel_of_fortune.md) entities. |

Once the spin has completed, the [wheel of fortune sensors](./entities/wheel_of_fortune.md) are refreshed straight away. The service will fail if the spin could not be made.

This service optionally returns the following [response data](https://www.home-assistant.io/docs/scripts/perform-actions/#use-templates-to-handle-response-data) for each targeted entity

| Attribute                | Type      | Description                                                                                                           |
| ------------------------ | --------- | --------------------------------------------------------------------------------------------------------------------- |
| `prize_value`            | `integer` | The value of the prize that was won, as reported by Octopus Energy. This will be empty if the spin didn't win a prize with a value. The unit of the prize is not currently known by the integration, so depending on your account this could be Octoplus points or account credit in pence. |

#### Automation Example

For automation examples, please refer to the available [blueprints](./blueprints.md#wheel-of-fortune).

The response data can be captured using `response_variable`. The response is keyed by the entity id of each targeted sensor.

```yaml
- action: octopus_energy.spin_wheel_of_fortune
  target:
    entity_id: sensor.octopus_energy_{{ACCOUNT_ID}}_wheel_of_fortune_spins_electricity
  response_variable: spin_result
- action: persistent_notification.create
  data:
    message: >
      Wheel of fortune prize: {{ (spin_result.values() | first).prize_value }}
```

## Cost Trackers

The following services are available if you have set up at least one [cost tracker](./setup/cost_tracker.md).

### octopus_energy.update_cost_tracker

This service allows the user to turn the tracking on/off for a given [cost tracker](./setup/cost_tracker.md) sensor.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the cost tracker sensor(s) whose configuration is to be updated. |
| `data.is_tracking_enabled`      | `no`    | Determines if tracking should be enabled (true) or disabled (false) for the specified cost trackers |

#### Automation Example

For automation examples, please refer to the available [blueprints](./blueprints.md#cost-tracker).

### octopus_energy.reset_cost_tracker

Resets a given [cost tracker](./setup/cost_tracker.md) sensor back to zero before it's normal reset time.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the cost tracker sensor(s) that should be reset. |

### octopus_energy.adjust_accumulative_cost_tracker

Allows you to adjust the cost/consumption for any given date recorded by an accumulative [cost tracker](./setup/cost_tracker.md) sensor (e.g. week or month).

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the cost tracker sensor(s) that should be updated (e.g. `sensor.octopus_energy_cost_tracker_{{COST_TRACKER_NAME}}_week` or `sensor.octopus_energy_cost_tracker_{{COST_TRACKER_NAME}}_month`). |
| `data.date`              | `no`     | The date of the data within the cost tracker to be adjusted. |
| `data.consumption`       | `no`     | The new consumption recorded against the specified date. |
| `data.cost`              | `no`     | The new cost recorded against the specified date. |

### octopus_energy.adjust_cost_tracker

Allows you to adjust the consumption for any given period recorded by a [cost tracker](./setup/cost_tracker.md) sensor representing today.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the cost tracker sensor(s) that should be updated (e.g. `sensor.octopus_energy_cost_tracker_{{COST_TRACKER_NAME}}`). |
| `data.date`              | `no`     | The date of the data within the cost tracker to be adjusted. |
| `data.consumption`       | `no`     | The new consumption recorded against the specified date. |

## Heat Pump

The following services are available if you have a heat pump registered against your account.

### octopus_energy.boost_heat_pump_zone

Allows you to boost a given heat pump zone for a set amount of time.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the heat pump zone boost mode should be applied to (e.g. `climate.octopus_energy_heat_pump_{{HEAT_PUMP_ID}}_{{ZONE_CODE}}`). |
| `data.hours`              | `no`     | The number of hours to turn boost mode on for. This can be between 0 and 12. |
| `data.minutes`       | `no`     | The number of minutes to turn boost mode on for. This can be 0, 15, or 45. |
| `data.target_temperature`       | `yes`     | The optional target temperature to boost to. If not supplied, then the current target temperature will be used. |

!!! note

    If you boost and a target temperature is both not provided and not defined on the sensor itself, then a default value will be set. This will be 30 degrees C.

### octopus_energy.boost_water_heater

Allows you to boost a given heat pump water heater for a set amount of time.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The name of the heat pump water heater boost mode should be applied to (e.g. `water_heater.octopus_energy_heat_pump_{{HEAT_PUMP_ID}}`). |
| `data.hours`              | `no`     | The number of hours to turn boost mode on for. This can be between 0 and 12. |
| `data.minutes`       | `no`     | The number of minutes to turn boost mode on for. This can be 0, 15, or 45. |
| `data.target_temperature`       | `yes`     | The optional target temperature to boost to. If not supplied, then the current target temperature will be used. |

!!! note

    If you boost and a target temperature is both not provided and not defined on the sensor itself, then a default value will be set. This will be 50 degrees C.

### octopus_energy.set_heat_pump_flow_temp_config

Allows you to set the heat pump configuration for fixed and weather compensated flow temperatures, with the option to select which is active.

!!! warning
    Changing this configuration without a good understanding of heat loss and emitter output can cause cycling, defrosting, or incorrect heat delivery. 

!!! note
    Corresponding sensors will not update straight away upon calling.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | Any climate entity belonging to the heat pump which the configuration should be applied to (e.g. `climate.octopus_energy_heat_pump_{{HEAT_PUMP_ID}}_{{ZONE_CODE}}`). |
| `data.weather_comp_enabled`              | `no`     | Switches weather compensation on or off. |
| `data.weather_comp_min_temperature`       | `no`     | Minimum allowable temperature for weather compensation, typically no lower than 30. |
| `data.weather_comp_max_temperature`       | `no`     | Maximum allowable temperature for weather compensation, typically no higher than 70. |
| `data.fixed_flow_temperature`        | `no`     | If a fixed flow temperature is enabled this value will be used, typically between 30 and 70. |

### octopus_energy.set_heat_pump_hush_mode

Sets the hush mode on a given heat pump.

!!! note
    There does not seem to be any API that can be used to determine if a heat pump is in hush mode or not

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | Any climate entity belonging to the heat pump which the configuration should be applied to (e.g. `climate.octopus_energy_heat_pump_{{HEAT_PUMP_ID}}_{{ZONE_CODE}}`). |
| `data.is_enabled`              | `no`     | Determines if the hush mode is enabled or disabled. |

## Intelligent

The following services are available if you are on an intelligent tariff.

### octopus_energy.set_charging_duration_capped

Enables or disables the charging duration cap for a given intelligent device.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The smart charge switch entity for the intelligent device you want to update (e.g. `switch.octopus_energy_{{DEVICE_ID}}_intelligent_smart_charge`). |
| `data.is_enabled`              | `no`     | Determines if the charging duration cap is enabled or disabled. |

### octopus_energy.refresh_intelligent_dispatches

Refreshes intelligent dispatches for a given account.

!!! info

    This service is only available if you have switched to [manual polling](./setup/account.md#manually-refresh-intelligent-dispatches) in your configuration.

!!! warning

    This service can only be called once every minute to a maximum of 20 times per hour.

| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The [dispatching](./entities/intelligent.md#is-dispatching) entity that you want to refresh the content for (e.g. `binary_sensor.octopus_energy_{{DEVICE_ID}}_intelligent_dispatching`). |

#### Automation Example

For an automation example, please refer to the available [blueprint](./blueprints.md#manual-intelligent-dispatch-refreshes).

### octopus_energy.get_point_in_time_intelligent_dispatch_history

Retrieve the intelligent dispatch history which was active for a given point in time based on up to the last 48 hours of intelligent dispatches that have been captured locally. This can be used to determine why [is dispatching](./entities/intelligent.md#is-dispatching) or [off peak](./entities/electricity.md#off-peak) might have turned on during a certain time period.

!!! info

    The OE API doesn't provide historic intelligent dispatch information, so this information is stored locally as it changes. Therefore depending on how often your dispatch information refreshes, it can take a while for data to become available.

!!! note

    The data that powers this service is available at `config/.storage/octopus_energy.intelligent_dispatches_history_{{DEVICE_ID}}`


| Attribute                | Optional | Description                                                                                                           |
| ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------- |
| `target.entity_id`       | `no`     | The [dispatching](./entities/intelligent.md#is-dispatching) entity that you want to refresh the content for (e.g. `binary_sensor.octopus_energy_{{DEVICE_ID}}_intelligent_dispatching`). |
| `data.point_in_time`     | `no`     | The point in time to get the historic dispatch information that was active at the time.


## Miscellaneous

### octopus_energy.purge_invalid_external_statistic_ids

This action requires a Home Assistant administrator.

For removing all external statistics that are associated with meters that don't have an active tariff. This is useful if you've been using the integration and obtained new smart meters.

### octopus_energy.clear_all_cache_files

This action requires a Home Assistant administrator.

Removes all cache files that the integration has stored on disk (e.g. account, tariff and intelligent device caches), forcing the affected data to be reloaded from the API. This is useful if you suspect cached data has become stale or corrupted.

### octopus_energy.refresh_all_data

Immediately asks Octopus for fresh data from the loaded account, meter, tariff, device and Octoplus sources, then updates the consumption and cost sensors derived from that data. This action bypasses their normal refresh timers, preserves existing data when an API request fails, and requires a Home Assistant administrator. It can be called once per minute per account.

| Attribute | Optional | Description |
| --- | --- | --- |
| `data.account_id` | `yes` | Select one account. Leave it out to refresh every loaded Octopus account. |

The optional response reports `refreshed`, `unchanged` and `failed` source counts for each account, plus the latest meter interval end when available. It also reports `dashboard_refresh_requested: true` after emitting the `octopus_energy_refresh_all` event. A trigger-based dashboard can listen for that event to update its own account queries; those dashboard updates run after the action returns.

### octopus_energy.get_electricity_meter_readings

Returns one page of cumulative register readings from Octopus for the active electricity meters on a configured account. This includes any opening or customer-submitted readings Octopus returns in that page. This action requires a Home Assistant administrator. Use `response_variable` to access the result in a script or automation.

| Attribute | Optional | Description |
| --- | --- | --- |
| `data.account_id` | `yes` | The Octopus account number configured in Home Assistant. Leave it out if only one account is configured. |
| `data.mpan` | `yes` | The meter point number to include. The default includes all active electricity meters on the account. |
| `data.limit` | `yes` | Maximum readings per meter from 1 to 50, default 10. |

Each item in the returned `meters` list contains `mpan`, `direction`, `serial_number`, `readings` and `has_more`. Each reading includes its timestamp, source, type and register values where Octopus provides them. An empty `readings` list means Octopus returned no readings for the meter. `null` means Octopus did not provide a readings result for that meter.

### octopus_energy.run_graphql_query

Runs an arbitrary GraphQL query or mutation against a given account for debugging. This action requires a Home Assistant administrator. Use `octopus_energy.call_graphql_operation` for customer API automations and scripts.

!!! warning

    This service can only be called once every minute.

| Attribute       | Optional | Description                                                                 |
| --------------- | -------- | ---------------------------------------------------------------------------- |
| `data.account_id` | `no`   | The id of the account the query should be run against.                       |
| `data.query`      | `no`   | The graphql query/mutation to run.                                           |
| `data.variables`  | `yes`  | The variables to supply alongside the query/mutation.                        |
| `data.target`     | `yes`  | Which graphql endpoint to target - `octopus` or `kraken`. |

This service returns the raw response (including any `errors`) from the graphql endpoint, so it can be inspected when reporting/diagnosing issues.

## Octopus Energy UK customer API

These actions are available under **Developer Tools → Actions** to Home Assistant administrators. In scripts and automations, set `response_variable` to use the result. Authenticated operations use the API key from the selected integration account. If there is only one account, you can omit `account_id`. Public REST reads require no account selection. Octopus applies its own permissions to each request, including role, account and product eligibility.

### octopus_energy.list_api_operations

Returns the bundled operation catalogue. Use `operation_type` to filter to `rest`, `query` or `mutation`, and `operation` to look up one name. GraphQL entries list argument types, which arguments are required, any schema defaults, whether you need to select return fields, and Octopus's published customer permissions. REST entries show path and query parameters, whether a key is used, and which endpoints support pagination.

The GraphQL catalogue is a snapshot of the UK reference operations for which Octopus lists the Customer viewer as allowed. REST covers the documented customer and public energy data reads, including products, grid areas, consumption, tariff rates and standing charges. Partner, call-centre and account acquisition workflows use their own access. See the [Octopus GraphQL reference](https://developer.oegb-kraken.energy/graphql/reference/) and [REST endpoint guide](https://developer.oegb-kraken.energy/guides/rest/api-endpoints/).

The [Kraken catalogue check](https://github.com/tmccc/homeassistant-octopus-energy/actions/workflows/check-customer-catalog.yml) runs every Sunday at 04:23 UTC and on demand. It uses public schema and reference data without account credentials. A failed comparison lists added, removed and changed customer operations and attaches the rebuilt catalogue for review. Reference build numbers alone do not trigger alerts. The check leaves the installed integration and account untouched.

### octopus_energy.call_graphql_operation

Set `operation` to a field from the catalogue, `operation_type` to `query` or `mutation` (default `query`), and `arguments` to the root field's inputs as a mapping. If the operation requires an `accountNumber` and you leave it out, the action uses the selected integration account's number. Optional `accountNumber` arguments are omitted unless you explicitly supply one. The selected account's API key authorizes the request.

For object, interface or union responses, set `selection` to the fields you need, enclosed in braces. Nested fields, aliases, inline fragments and directives are supported. You can pass nested field arguments inline, use the root argument variables, or declare additional `selection_variables` as a mapping of variable names to `{type, value}`. Scalars and enums return their values directly. The response carries Octopus's GraphQL `data` and any `errors`. Check for `errors` when handling a response, as Octopus can return data and errors together. Invoke a mutation only when you intend to perform the corresponding operation on your Octopus account.

```yaml
action: octopus_energy.call_graphql_operation
data:
  operation: account
  selection: |
    {
      status
      bills(first: $limit) {
        pageInfo { hasNextPage }
        edges { node { issuedDate } }
      }
    }
  selection_variables:
    limit:
      type: Int!
      value: 3
response_variable: octopus_account
```

### octopus_energy.call_rest_operation

Set `operation` to a REST operation name and supply the required `path_parameters` and optional `query_parameters` as mappings. For `account`, `path_parameters.account_number` defaults to the selected account number. The action returns Octopus's JSON fields and units. For paginated operations, `max_pages` defaults to 1 and can be set from 1 to 50. `results` combines pages in order and `next` is the first uncollected page URL, if any. Resume by passing its page parameters back to the same action as `query_parameters`.

```yaml
action: octopus_energy.call_rest_operation
data:
  operation: products
  query_parameters:
    is_business: false
response_variable: octopus_products
```

### octopus_energy.get_customer_billing

Returns balance, issued bill summaries, transactions and flags for further pages. `statement_limit` and `transaction_limit` each default to 10 and can be set from 1 to 50. Money values use integer `amount_minor_units` and an ISO currency code, for example `1234` with `GBP` represents £12.34.

A response can include a balance and statements with `null` transactions when Octopus does not provide usable amounts for the transaction page.

### octopus_energy.get_electricity_meter_status

Returns the account status, recorded consents and electricity meter points with current or pending agreements. Meter status includes tariff and supply dates, the last validated reading date and smart-tariff onboarding when Octopus provides it. Optionally use `mpan` to limit the result to one meter point. An empty or absent onboarding status leaves eligibility unknown.

### octopus_energy.get_smart_meter_data_preferences

Returns Octopus's recorded reading frequency and consent for reading analysis, when available to the account.

## Previous consumption

### octopus_energy.refresh_previous_consumption_data

For refreshing the consumption/cost information for a given previous consumption entity. This is useful when you've just installed the integration and want old data brought in or a previous consumption sensor fails to import (e.g. data becomes available outside of the configured offset). The service will raise a notification when the refreshing starts and finishes.

This service is only available for the following sensors

- `sensor.octopus_energy_electricity_{{METER_SERIAL_NUMBER}}_{{MPAN_NUMBER}}_previous_accumulative_consumption` (this will populate both consumption and cost)
- `sensor.octopus_energy_gas_{{METER_SERIAL_NUMBER}}_{{MPRN_NUMBER}}_previous_accumulative_consumption_m3` (this will populate both consumption and cost for both m3 and kwh)

!!! information

    Due to limitations with Home Assistant entities, this service will only refresh data for the associated statistic ids used for the recommended approach in the [energy dashboard](./setup/energy_dashboard.md#previous-day-consumption). This will not update the history of the entities themselves.

!!! warning

    If you are on intelligent, the cost data will not be correct for charges outside of the normal off peak times. This is because this data isn't available.
