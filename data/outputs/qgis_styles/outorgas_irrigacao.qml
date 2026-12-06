<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.0" styleCategories="Symbology">
  <renderer-v2 type="categorizedSymbol" attr="tipo_captacao" symbollevels="0" enableorderby="0">
    <categories>
      <category value="SUBTERRANEA" label="Outorga Subterrânea Vigente (Aquífero Urucuia)" symbol="0" render="true"/>
      <category value="SUPERFICIAL" label="Outorga Superficial Vigente (Rio / Canal)" symbol="1" render="true"/>
    </categories>
    <symbols>
      <symbol type="marker" name="0" alpha="1.0"><layer class="SimpleMarker" pass="0" enabled="1">
        <Option type="Map">
          <Option name="name" type="QString" value="diamond"/>
          <Option name="color" type="QString" value="139,92,246,255"/>
          <Option name="outline_color" type="QString" value="255,255,255,255"/>
          <Option name="size" type="QString" value="3.2"/>
        </Option></layer></symbol>
      <symbol type="marker" name="1" alpha="1.0"><layer class="SimpleMarker" pass="0" enabled="1">
        <Option type="Map">
          <Option name="name" type="QString" value="circle"/>
          <Option name="color" type="QString" value="6,182,212,255"/>
          <Option name="outline_color" type="QString" value="255,255,255,255"/>
          <Option name="size" type="QString" value="3.0"/>
        </Option></layer></symbol>
    </symbols>
  </renderer-v2>
</qgis>
