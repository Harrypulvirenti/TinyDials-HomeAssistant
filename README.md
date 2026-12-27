# TinyDials for Home Assistant

Choose which lights, switches and sensors appear in TinyDials on your Mac. You can also let the
widgets turn selected lights and switches on and off. Home Assistant and the Mac exchange messages
through an MQTT broker.

The automated tests use Home Assistant 2026.12.3 and a simulated broker.
**This version has not yet been tested end to end on a real Home Assistant.**

You need Home Assistant 2026.12 or later, a working [MQTT integration](https://www.home-assistant.io/integrations/mqtt/)
and a GitHub account. The built-in [Marketplace](https://www.home-assistant.io/integrations/marketplace/)
needs a GitHub connection for repositories added from a link.

You also need TinyDials for Mac with Home Assistant widgets. **There is no public release of
the Mac app with these widgets yet.** Read the warning in step 3 before you give the Mac access to your broker.

## 1. Install through the Marketplace

If you installed TinyDials with HACS, it carries over automatically without any action on your part.

1. Open **Settings → Marketplace** in Home Assistant. The first time, read and accept the warning.
2. Select **Add from link** in the upper-right corner. Under **GitHub link**, paste
   `https://github.com/Harrypulvirenti/TinyDials-HomeAssistant` and select **Add**.
3. If asked to connect GitHub, select **Continue**. Open the GitHub link, enter the code shown
   in Home Assistant and approve the connection. The Marketplace can only read public information.
   Return to Home Assistant.
4. If asked for a type, choose **Integration** and select **Add** again.
5. Open **TinyDials** in the list, select **Install** and confirm. The setup page opens,
   or a notice under **Settings → System → Repairs** asks you to restart Home Assistant first.

Updates appear under **Settings → Updates**. For repositories added from a link, the Marketplace
checks every 48 hours while GitHub stays connected.

**After an update**, restart Home Assistant, then **reload the browser page or restart the
Home Assistant app** before opening Configure. An open page can keep old translations and show
labels such as `show_as`. Closing and reopening Configure alone does not refresh them.
See the [release notes](CHANGELOG.md).

## 2. Choose what to show

1. If setup is not already open, go to **Settings → Devices & services → Add integration**
   and search for **TinyDials**.
2. Pick your entities in the list. Type to search, up to 64. The widgets offer them in this order.
   You cannot choose timestamp or uptime sensors. If another sensor has a time of day in its
   text, its widget shows no value.
3. Choose **Finish setup** to use the defaults, or **Edit an entity** to customise one.
   If there is only one entity, its settings open directly. Check the entity ID in parentheses after the name,
   especially when two devices have the same name.
4. Enter a short **Name in widgets**, or leave it empty to follow Home Assistant.
   **Show as** offers Light, Switch, Door, Window, Motion and General sensor for lights, switches
   and binary sensors. **Automatic** follows Home Assistant. General sensor uses Home Assistant’s
   wording for the state, such as Open or Closed. Other sensors always use their device class and unit.
5. **Control is off by default.** To switch a light or switch from a widget, turn on
   **Allow control from widgets** and use Automatic, Light or Switch. A plug powering a lamp can
   look like a light. Tapping it still switches the plug. Turn off control before using a door,
   window, motion or general sensor drawing. A binary sensor is always read-only.
6. Select **Next**, then **Edit another entity** or **Finish setup**. Closing before finishing
   discards the edits.

Later, open **Settings → Devices & services → TinyDials → Configure**.
**Choose entities** lets you add, remove or reorder entities and change the topic under **Advanced**.
Submit saves that list. **Edit an entity** lets you change several entities in a row.
Nothing in that editing session is saved until you select **Save and close**.
If another window saves changes first, open **Configure** again and repeat your edits.
If an entity changes identity while a page is open, start again and check the entity ID.

**No longer in Home Assistant** marks a missing entity in the editor. Its widget is unavailable
and cannot switch anything. The saved settings, including any previous permission, can apply
again if the same entity returns. Choosing a read-only drawing removes that permission.
If another entity takes the same ID, **Choose entities** lists the missing entries in a warning.
Saving on that page removes those entries and their settings. Close without saving to keep them.

> **Before you allow control**
>
> - **Never enable control for a heater, lock, door or anything else that can do harm.**
>   Anyone with the login from step 3 can switch devices you allow. You cannot cancel a tap
>   once it has been accepted. Some brokers allow much more. See step 3.
> - **A group switches every member**, even those without individual permission. Enable control
>   only if every member is safe to switch.
> - If a device without a unique ID reuses the entity ID of a device you allowed,
>   it inherits that permission.

## 3. Make a login for the Mac

Give the Mac its own login. Use an access file to limit it to reading TinyDials messages and sending taps.
These steps are for the Mosquitto broker app.

> **Mosquitto broker app versions 7.0 through 7.1.3 can ignore the access list.**
>
> See the [reported problem](https://github.com/home-assistant/app-mosquitto/issues/5)
> and [proposed fix](https://github.com/home-assistant/app-mosquitto/pull/6).
> On affected versions, assume every login can read all messages and send commands to any
> MQTT device, including locks. Your choices in TinyDials cannot prevent this.
> If you need restricted access, wait until you can verify that the broker enforces the list.
> Prepare the file before updating so other devices keep working when enforcement starts.

1. Open **Settings → Apps → Mosquitto broker → Configuration**. Under **Logins**, add
   `tinydials-mac` with a long, unique password.
2. Check **customize** and the broker configuration files before restarting. Keep any existing
   custom folder and settings. If you are setting this up for the first time, enable **customize**
   with `active: true` and `folder: mosquitto`. Save without restarting.
3. Look for an `acl_file` directive in the broker configuration, including the files in the custom folder.

   **If you already have an access list**, keep the existing `acl_file` directive. A second
   directive can replace the first and disable your existing rules. In the file it names,
   merge just the following permissions for the Mac. Keep the rules for other users.

   ```text
   user tinydials-mac
   topic read tinydials/#
   topic write tinydials-command/#
   ```

   **Only if there is no `acl_file` directive**, create these two files in the custom folder
   under `share`. The example uses `mosquitto`. If you use another folder, adjust the path
   to match. If either filename is taken, choose a new one and make sure `acl_file` names the access list you create.

   `acl.conf`:

   ```text
   acl_file /share/mosquitto/accesscontrollist
   ```

   `accesscontrollist`:

   ```text
   user addons
   topic readwrite #

   user homeassistant
   topic readwrite #

   user tinydials-mac
   topic read tinydials/#
   topic write tinydials-command/#
   ```

4. **Check that every other login keeps the permissions it needs.** Add any missing users and their topic rules.
   - **Home Assistant itself.** **Settings → Devices & services → MQTT**, open the menu with the three dots and choose **Reconfigure**. Read
     **Username** and close the window without saving. If it is not `homeassistant` or `addons`, add it. Without it, all your MQTT devices would stop.
   - **The other logins** in the list of step 1.
   - **Devices and programs with a login of their own**, such as Zigbee2MQTT or a sensor. This can also be the name of a Home Assistant user.
5. Restart the Mosquitto broker app. Check that your other devices still work. If a device stops working, check its permissions and restart the broker after correcting them.

For a display that only shows and never switches, leave out the line `topic write`. This too has an effect only once the app applies the file.

> **When the broker starts enforcing the list**
>
> A missing login can lose access when the broker starts enforcing the file. Check the list
> before updating. After each update, check your devices and repeat the test below.
> If something stops working, add any missing permissions and restart the broker.

### Check what the login can do

For an encrypted connection, configure the [Mosquitto broker app](https://github.com/home-assistant/app-mosquitto/blob/HEAD/mosquitto/DOCS.md)
with a certificate and key. Use a broker name that matches the certificate and make sure your Mac
trusts it. **Enable TLS in both MQTT Explorer and TinyDials**, normally on port **8883**.
Adding a certificate still leaves the unencrypted port **1883** open by default.

Without TLS, TinyDials accepts only a local IP address. Anyone on the network could read your
login and messages. Use this option only on a trusted network. Never expose the broker to the internet.

Use a test topic that no device acts on. Change the example topic below if necessary.

1. Install [MQTT Explorer](https://apps.apple.com/app/mqtt-explorer/id1455214828?mt=12).
   Enter the broker address as **Host**, select the port and TLS setting above, and use the Mac
   login from step 3. Connect and look for your first word (normally `tinydials`). If it is missing,
   check the address, login and first word before continuing.
2. In Home Assistant, open **Settings → Devices & services → MQTT** and choose the gear. Under **Listen to a topic**, enter `tinydials-check/test` and
   choose **Start listening**.
3. In MQTT Explorer, under **Publish**, enter the topic `tinydials-check/test` and the text `from the Mac`. Leave **retain** off and publish. Does the
   text appear in Home Assistant?
4. In Home Assistant, under **Publish a packet**, enter the same topic and the text `from home`. Leave **Retain** off and publish. Does `tinydials-check`
   appear in the list of MQTT Explorer?

| Result | Meaning |
| --- | --- |
| **Yes** to one or both | The login has more access than intended. Disconnect the Mac and review the broker settings. |
| **No** to both | Neither test message arrived. This is consistent with the access list but does not prove that all other topics are blocked. |

Afterwards, delete the connection in MQTT Explorer, because it keeps the password.

### Connect TinyDials on the Mac

Open **Home Assistant** in TinyDials. Enter the broker address without a scheme in **Broker**.
Set **Use TLS** and **Port** to match MQTT Explorer. For **First word**, enter the same
word as in the integration, normally `tinydials`. Enter the Mac broker username and password
and choose **Connect**. Use the dedicated broker login here. Keep your Home Assistant login private.

## If something is wrong

A `busy` message means TinyDials refused a tap. You can tap the same light or switch again as
soon as it reports the requested state or the call finishes. After 10 seconds, TinyDials asks
Home Assistant to cancel a slow call and lets you tap again. **Check the device first** because
the command may still take effect. TinyDials never queues or retries taps.

TinyDials allows up to eight running calls in total, including calls still running after a
cancellation request. It also refuses new taps after 256 accepted taps in 70 seconds.
Repeated warnings of the same kind are grouped. The next warning after two minutes counts
the ones left out.

| You see | Do |
| --- | --- |
| TinyDials is not in the list of integrations | Check that **Settings → Marketplace** shows TinyDials as installed. Check **Settings → System → Repairs** for a restart notice. |
| "Set up the MQTT integration first" | Add MQTT under **Devices & services**, then TinyDials again. |
| "Another Home Assistant is using the TinyDials topic" under **Repairs** | See below. |
| Nothing arrives on the Mac | Check the login and the access lines. The log of the Mosquitto app names a refused login. |
| Other MQTT devices stopped after an update of the Mosquitto app | Their login is probably missing in the access file. See step 3, "When the broker starts enforcing the list". |
| A tap does nothing | Is **Allow control from widgets** on? Is `topic write` there? Home Assistant's log says why it refused a tap: "Refused a message from TinyDials". "expired" can mean the tap arrived late or the Mac and Home Assistant clocks differ. |

**Two Home Assistants on one broker** need two names. In one of them choose **Configure → Choose entities**, open **Advanced** and enter another first
word, such as `tinydials-cabin`. The Mac's login then needs the two lines for it as well: `topic read tinydials-cabin/#` and
`topic write tinydials-cabin-command/#`. If the other Home Assistant is gone for good, open the notice under **Repairs** and
confirm it instead.

## Remove it

1. Under **Settings → Devices & services → TinyDials**, open the three-dot menu and choose
   **Delete**. The integration clears the retained message only while MQTT is connected and
   the message belongs to this Home Assistant. If it cannot clear the message, the last readings
   become **Stale** when updates stop. Disabling the integration also leaves the message in place.
2. If TinyDials is still installed, open it under **Settings → Marketplace**. Open the three-dot
   menu and choose **Uninstall**. If the setup is still present, the Marketplace offers to delete
   it too. Keep MQTT connected during deletion. Restart Home Assistant if a repair asks you to.
3. In TinyDials on the Mac, open **Home Assistant**. If you saved the login, choose **Forget**.
   For a temporary login, choose **Disconnect** or quit TinyDials.
4. Remove `tinydials-mac` from the broker logins and remove its user entry and topic permissions
   from the access list, including any extra first words you configured. Keep other users’ rules.
   Restart the Mosquitto broker app.

## Run the tests

Install [uv](https://docs.astral.sh/uv/) and run `./test.sh` from the repository root.
It downloads Python and the test dependencies on the first run. The examples in
[`contracts/v1`](contracts/v1) use made-up data. You do not need a running broker.
