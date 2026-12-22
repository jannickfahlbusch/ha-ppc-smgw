import asyncio
import logging

import httpx
import urllib3

from custom_components.ppc_smgw.gateways.emh.emhcasa.emh_client import (
    EMHCasaClient,
)
from custom_components.ppc_smgw.gateways.gateway import Gateway
from custom_components.ppc_smgw.gateways.reading import (
    Information,
    build_fake_information,
)

# Needed as the SMGW uses a self-signed certificate
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class EMHGateway(Gateway):
    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        websession: httpx.AsyncClient,
        logger: logging.Logger,
        debug: bool = False,
        meter_id: str | None = None,
    ) -> None:
        super().__init__(host, username, password, websession, logger, debug)

        self.dynamic_obis_discovery_enabled = True

        self.client = EMHCasaClient(
            base_url=host,
            username=username,
            password=password,
            httpx_client=websession,
            logger=logger,
            meter_id=meter_id,
        )

    async def get_data(self) -> Information:
        self.logger.info("Getting data from EMH CASA gateway")

        if self.debug:
            self.logger.debug("Debugging enabled, returning fake data")

            # It takes around 15 seconds for the GW to respond to all calls
            # We should emulate this here to avoid timing issues
            await asyncio.sleep(15)
            self.data = build_fake_information()
        else:
            self.data = await self.client.get_data()

        return self.data
