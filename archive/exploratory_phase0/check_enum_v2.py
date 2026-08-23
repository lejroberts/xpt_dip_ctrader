#!/usr/bin/env python3
"""Debug script to check ProtoOAExecutionType enum values."""

from ctrader_open_api.messages import OpenApiModelMessages_pb2 as MODEL

print("=" * 60)
print("ProtoOAExecutionType enum values")
print("=" * 60)

exec_type = MODEL.ProtoOAExecutionType

# Check specific values
values_to_check = [
    'ORDER_FILLED',
    'ORDER_REJECTED', 
    'ORDER_EXPIRED',
    'ORDER_CANCELLED',
    'ORDER_PARTIAL_FILL'
]

print("\nCommon execution types:")
for name in values_to_check:
    try:
        value = exec_type.Value(name)
        print(f"{name:30} = {value}")
    except:
        print(f"{name:30} = NOT FOUND")

print("\n" + "=" * 60)
print(f"So if we're getting executionType=2, it is: {exec_type.Name(2)}")
print("=" * 60)
