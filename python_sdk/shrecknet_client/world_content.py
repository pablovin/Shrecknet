"""Client for the ShreckWorld service's administrator content-package endpoints.

Use the ShreckWorld API base URL (not the Shrecknet identity service URL) and
the administrator's current access token. The SDK never stores the token on disk.
"""
from pathlib import Path
import json
import httpx


class WorldContentPackages:
    def __init__(self, base_url: str, token: str, ontology_id: int):
        self.base_url=base_url.rstrip("/")+"/api/v1/content-packages/ontologies/"+str(ontology_id)
        self.headers={"Authorization":f"Bearer {token}"}

    async def _json(self, method, path, **kwargs):
        async with httpx.AsyncClient(headers=self.headers,timeout=240) as client:
            response=await client.request(method,self.base_url+path,**kwargs)
            response.raise_for_status()
            return response.json()

    async def catalog(self):
        return await self._json("GET","/catalog")

    async def export(self, selection):
        return await self._json("POST","/jobs/export",json=selection)

    async def inspect(self, package: Path):
        with package.open("rb") as stream:
            return await self._json("POST","/inspect",files={"file":(package.name,stream,"application/zip")})

    async def preview(self, package: Path, selection):
        with package.open("rb") as stream:
            return await self._json("POST","/import",files={"file":(package.name,stream,"application/zip")},
                                    data={"selection":json.dumps(selection)})

    async def import_content(self, package: Path, selection, confirmation: str):
        with package.open("rb") as stream:
            return await self._json("POST","/jobs/import",files={"file":(package.name,stream,"application/zip")},
                                    data={"selection":json.dumps(selection),"confirmation":confirmation})

    async def jobs(self):
        return await self._json("GET","/jobs")

    async def job(self, job_id: str):
        return await self._json("GET","/jobs/"+job_id)

    async def resume(self, job_id: str):
        return await self._json("POST","/jobs/"+job_id+"/resume")

    async def download(self, job_id: str, destination: Path):
        async with httpx.AsyncClient(headers=self.headers, timeout=240) as client:
            async with client.stream("GET",self.base_url+"/jobs/"+job_id+"/download") as response:
                response.raise_for_status()
                with destination.open("xb") as stream:
                    async for chunk in response.aiter_bytes():
                        stream.write(chunk)
        return destination
