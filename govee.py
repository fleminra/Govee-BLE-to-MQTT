import struct

def parse(payload):
  t1, t2, t3, battery_pct = struct.unpack('xx B B B B', payload)
  iTemp = ((t1 << 16) | (t2 << 8) | t3)
  bNegative = iTemp & 0x800000 # check sign bit
  iTemp = iTemp & 0x7ffff
  temperature_C = iTemp / 10000.

  if bNegative: # apply sign bit
    temperature_C = -temperature_C

  humidity_pct = (iTemp % 1000) / 10.

  return temperature_C, humidity_pct, battery_pct
