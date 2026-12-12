"""Constants for the Yamaha DME integration."""

DOMAIN = "yamaha_dme"

CONF_PORT = "port"
CONF_PARAMETERS = "parameters"

# Level meter update period requested from the DME (SMC command), in ms. Meter
# cards ask for a faster one while they are open.
METER_CYCLE_MS = 500

# Acknowledging a command later than this (seconds) means that the DME's send
# queue is full of meter readings, so they arrive late as well.
MAX_RESPONSE_TIME = 0.25
