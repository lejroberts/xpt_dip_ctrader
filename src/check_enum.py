#!/usr/bin/env python3
"""Debug script to check ProtoOAExecutionType enum values."""

from ctrader_open_api import Protobuf

print("=" * 60)
print("ProtoOAExecutionType enum values")
print("=" * 60)

exec_type = Protobuf.ProtoOAExecutionType

# Check specific values
values_to_check = [
    'ORDER_FILLED',
    'ORDER_REJECTED', 
    'ORDER_EXPIRED',
    'ORDER_CANCELLED',
    'ORDER_PARTIAL_FILL'
]

for name in values_to_check:
    try:
        value = exec_type.Value(name)
        print(f"{name:30} = {value}")
    except:
        print(f"{name:30} = NOT FOUND")

print("\nAll available values:")
print("-" * 60)
for name, value in exec_type.items():
    print(f"  {name:30} = {value}")

print("\n" + "=" * 60)
