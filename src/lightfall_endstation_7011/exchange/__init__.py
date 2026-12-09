"""Load-lock sample exchanger for the 7.0.1.1 endstation.

The exchanger runs as its own process on the NATS bus (see the design notes). This
package holds its pure, hardware-free parts first: ``vision`` turns camera frames into
the measurements the sequencer needs (slot alignment, gripper state, dock deflection).
"""
