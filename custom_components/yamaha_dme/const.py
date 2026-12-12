"""Constants for the Yamaha DME integration."""

DOMAIN = "yamaha_dme"

CONF_PORT = "port"
CONF_PARAMETERS = "parameters"

# Level meter update period requested from the DME (SMC command), in ms. Meter
# cards ask for a faster one while they are open.
METER_CYCLE_MS = 500
