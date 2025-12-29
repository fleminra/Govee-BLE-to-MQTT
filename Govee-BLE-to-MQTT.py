#! /usr/bin/env python3

import asyncio
import json
import logging

import paho.mqtt
import paho.mqtt.client

from dbus_fast.aio import MessageBus
from dbus_fast.constants import BusType, MessageType
from dbus_fast.message import Message

import govee

MQTT_SERVER_HOSTNAME = '192.168.1.2'

ADAPTER_IFACE = 'org.bluez.Adapter1'
DEVICE_IFACE  = 'org.bluez.Device1'
BLUEZ_SERVICE = 'org.bluez'

logging.basicConfig(format='%(asctime)s - %(levelname)s - %(message)s', level=logging.INFO)

def publish_homeassistant_discovery(mqtt_client, sensor_mac_address):
  '''MQTT Discovery per https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery'''

  sanitized_sensor_mac_address = sensor_mac_address.replace(':', '')
  discovery_base_topic = f'homeassistant/sensor/govee_{sanitized_sensor_mac_address}'
  base_topic = f'ble/govee_{sanitized_sensor_mac_address}'
  
  # unique device identifier
  device = {
    'identifiers': [f'govee_{sanitized_sensor_mac_address}'],
    'name': f'Govee {sensor_mac_address}',
    'model': 'Govee BLE Thermometer/Hygrometer',
    'manufacturer': 'Govee'
  }
  
  for name, unit, json_field_name in [
      ('temperature', '°C', 'temperature_C'),
      ('humidity',    '%',  'humidity_pct'),
      ('battery',     '%',  'battery_pct')
  ]:
    message = {
        'name': name.capitalize(),
        'device_class': name,
        'state_topic': f'{base_topic}/state',
        'unit_of_measurement': unit,
        'value_template': f'{{{{ value_json.{json_field_name} }}}}',
        'unique_id': f'govee_{sanitized_sensor_mac_address}_{name}',
        'device': device
      }
    logging.info(message)
    mqtt_client.publish(
      discovery_base_topic + f'{name}/config',
      json.dumps(message),
      retain=True
    )

async def main():
  # connect to system D-Bus
  dbus_bus = await MessageBus(bus_type=BusType.SYSTEM).connect()

  # find hci adapter path
  introspect_root = await dbus_bus.introspect(BLUEZ_SERVICE, '/')
  root_obj = dbus_bus.get_proxy_object(BLUEZ_SERVICE, '/', introspect_root)
  manager = root_obj.get_interface('org.freedesktop.DBus.ObjectManager')
  objects = await manager.call_get_managed_objects()

  adapter_path = next((p for p, ifs in objects.items() if ADAPTER_IFACE in ifs), None)

  if not adapter_path:
    logging.info('no Bluetooth adapter found')
    return

  # power on and start discovery
  adapter_obj = dbus_bus.get_proxy_object(BLUEZ_SERVICE, adapter_path,
                                          await dbus_bus.introspect(BLUEZ_SERVICE, adapter_path))
  adapter = adapter_obj.get_interface(ADAPTER_IFACE)

  await adapter.set_powered(True)
  await adapter.call_start_discovery()

  logging.info(f'started discovery on {adapter_path}')

  dbus_bus._add_match_rule(
    "type='signal',interface='org.freedesktop.DBus.ObjectManager',member='InterfacesAdded'"
  )

  published_sensor_mac_addresses = set()

  def handle_dbus_signal(msg: Message):
    if msg.message_type != MessageType.SIGNAL:
      return
    if msg.member != 'InterfacesAdded':
      return
    if msg.interface != 'org.freedesktop.DBus.ObjectManager':
      return

    object_path, interfaces = msg.body
    device = interfaces.get(DEVICE_IFACE)
    if not device:
      return

    def get_variant_value(obj):
      if obj is not None:
        return obj.value

    mac_address = get_variant_value(device.get('Address'))
    name        = get_variant_value(device.get('Name'))
    rssi        = get_variant_value(device.get('RSSI'))

    sanitized_mac_address        = mac_address.replace(':', '')
    sanitized_mac_address_prefix = sanitized_mac_address[:6]

    manufacturer_data_variant = device.get('ManufacturerData')
    if not manufacturer_data_variant:
      return

    manufacturer_data_dict = manufacturer_data_variant.value

    for i, (company_id, payload_variant) in enumerate(manufacturer_data_dict.items()):
      payload = bytes(payload_variant.value)

      if (name is not None
          and name.startswith('GV')
          and company_id == 1):
        temperature_C, humidity_pct, battery_pct = govee.parse(payload[:6])

        if mac_address not in published_sensor_mac_addresses:
          publish_homeassistant_discovery(mqtt_client, mac_address.upper())
          published_sensor_mac_addresses.add(mac_address)

        sanitized_mac_address = mac_address.replace(':', '')
        state_topic = f'ble/govee_{sanitized_mac_address}/state'
        message = {
          'temperature_C': temperature_C,
          'humidity_pct':  humidity_pct,
          'battery_pct':   battery_pct
        }
        logging.info(f'topic={state_topic} message={message}')

        publish_result = mqtt_client.publish(state_topic, json.dumps(message))
        if publish_result.rc != paho.mqtt.client.MQTT_ERR_SUCCESS:
          logging.error(f'publish error: {publish_result}')

  dbus_bus.add_message_handler(handle_dbus_signal)

  try:
    await asyncio.get_running_loop().create_future()
  except asyncio.CancelledError:
    pass
  finally:
    await adapter.call_stop_discovery()

def on_connect(client, userdata, flags, rc):
  logging.info(f'connected to MQTT server, with result code: {rc}')

def on_disconnect(client, userdata, rc):
  logging.error(f'disconnected from MQTT server, with result code: {rc}')

if __name__ == '__main__':
  mqtt_client = paho.mqtt.client.Client()
  mqtt_client.on_connect = on_connect
  mqtt_client.on_disconnect = on_disconnect
  
  mqtt_client.connect(MQTT_SERVER_HOSTNAME, 1883, 60)
  mqtt_client.loop_start()

  asyncio.run(main())
