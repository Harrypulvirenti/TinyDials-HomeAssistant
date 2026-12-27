# TinyDials release notes

## 0.1.4

- Setup and Configure share one list. Add entities, edit with the pencil, remove with the
  bin and drag to reorder. Submit saves everything, including the MQTT first word under Advanced.
- Existing configurations keep their order and settings. Changing the entity in a saved row
  or a returned draft turns control off and asks you to check the new device.
  Errors identify the affected entities and keep the draft available for correction.
- The editor carries its labels and drawing names in English, Spanish or Italian. Restart
  Home Assistant after updating. Reload an open page to refresh the surrounding instructions.

## 0.1.3

**After updating, restart Home Assistant, then reload the browser page or restart the Home
Assistant app.** The new setup pages need updated translations. If you see `show_as` or
another unexpected label, reopening Configure alone will not refresh it.

- Choose **Configure → Edit an entity** to change its widget name, drawing and control in one place.
  Edit several entities and select **Save and close** to apply the changes together.
- Lights, switches and binary sensors can appear as a light, switch, door, window, motion
  detector or general sensor.
- Only real lights and switches can be controlled. Choose Automatic, Light or Switch to use
  control. Binary sensors always stay read-only.
- Existing choices carry over. If a saved drawing conflicts with control, control turns off.
- An older Configure window cannot overwrite newer settings. If an entity is replaced during
  setup, start again to confirm the new selection. Missing entities are marked in the editor
  and cannot be controlled.
