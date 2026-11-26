# Plataforma de gestão de rede

A plataforma local abre no **Inventário**, onde você cadastra e gerencia os equipamentos
da rede. A aba **Mapa** mostra a topologia e permite organizar os equipamentos e as conexões.

## Abrir no Mac

Na primeira vez, clone o repositório no Terminal:

```sh
git clone https://github.com/lucasgarciamoreira92-rgb/plataforma-de-rede.git
cd plataforma-de-rede
```

Para abrir uma versão nova, encerre o aplicativo e execute na pasta do projeto:

```sh
git pull --ff-only origin main
sh "./Iniciar no Mac.command"
```

O iniciador requer Python 3.10 ou superior e abre o inventário em
`http://127.0.0.1:8766/`. Mantenha o Terminal aberto durante o uso. Na primeira
vez que usar SSH, instale a dependência pelo comando indicado abaixo.

## Abrir no Windows

1. Extraia o ZIP em uma pasta e execute `Iniciar.cmd`.
2. Abra no navegador o endereço mostrado no terminal, normalmente `http://127.0.0.1:8766/`.
3. Mantenha a janela do terminal aberta enquanto usa o aplicativo. Para encerrar, pressione Ctrl+C nela.

## Conexão SSH e leitura da configuração

Cadastre o equipamento pelo **Inventário** e abra **Conexão SSH** na ficha. Informe o
IP de gerência ou DNS, a porta, o usuário e a plataforma. Digite a senha no campo
**Senha SSH** e clique em **Conectar** para abrir o console. Com **Chave SSH local**,
a plataforma usa o agente SSH ou as chaves padrão do usuário do computador.

No primeiro acesso, a plataforma mostra a chave recebida do equipamento antes de
autenticar. Se você reconhece a chave, clique em **Confiar e continuar**. A impressão
digital aparece na confirmação para que você possa compará-la com uma fonte confiável.
Nos acessos seguintes, a plataforma confere a chave registrada. Se o equipamento
trocar de chave, confirme a troca com o responsável antes de redefinir a confiança
na ficha.

Use uma conta com permissões para as operações que pretende fazer. **Testar conexão**
confere a autenticação e **Ler configuração** consulta e resume a configuração
disponível.

No Mac, marque **Lembrar senha neste Mac** antes de conectar ou testar com uma
senha. Após a autenticação, a plataforma guarda a credencial nas Chaves do macOS
para reusar no mesmo equipamento. Você pode digitar uma nova senha quando precisar
substituí-la ou usar **Esquecer senha salva** na ficha da conexão.
O computador que roda a plataforma precisa alcançar a rede de gerência do equipamento.

A coleta oferece perfis para MikroTik RouterOS, Huawei VRP e Huawei OLT. A plataforma
guarda o conteúdo recebido do equipamento em `.data/router-ssh/`. Na ficha da conexão,
**Baixar configuração** salva o texto em um arquivo .txt para análise posterior. O resumo
conta entradas da configuração coletada. Tanto o arquivo local quanto o texto da coleta
podem conter senhas, chaves e dados internos da rede. Mantenha-os em local protegido.

Faça uma nova leitura para substituir uma coleta antiga com linhas omitidas. O
equipamento e as permissões da conta determinam os dados disponibilizados pelo
comando. Quando a saída reporta falha em parte da exportação, a ficha sinaliza
essa condição e mantém o texto recebido disponível para diagnóstico.

O aplicativo usa a pasta `.data` ao lado do código para guardar o mapa e as conexões.
Preserve essa pasta ao atualizar uma instalação existente.

### Interfaces e endereços IP

Abra **Interfaces e IPs** após coletar a configuração em execução. A ficha lista as
interfaces e os endereços encontrados na coleta. Selecione a interface e revise o
antes e o depois. **Aplicar no equipamento** envia a alteração por SSH. A plataforma
compara a configuração atual com a prévia e confirma o resultado com uma nova leitura.
Se a configuração mudou desde a coleta, leia novamente antes de revisar.

| Perfil | Alterações disponíveis |
| --- | --- |
| MikroTik RouterOS | Editar descrição da interface e adicionar IPv4 ou IPv6 estático em CIDR |
| Huawei VRP com aplicação imediata | Editar descrição e adicionar IPv4 secundário em uma interface com IPv4 principal |
| Huawei OLT | Consulta por SSH |

As operações de IP adicionam um endereço e preservam os que já estão configurados.
No Huawei VRP, a plataforma aplica na configuração em execução. Para manter a
mudança após reiniciar, use o processo de salvamento da sua rede.

### Console SSH

Abra **Console SSH** na linha do equipamento para usar a CLI nativa dentro do
inventário. O terminal encaminha o teclado, inclusive Tab, setas e Ctrl+C, e
acompanha o tamanho do painel. Você pode colar comandos e navegar pelos modos
que o equipamento oferece para a conta autenticada.

Use o perfil **Outros fabricantes (console SSH)** para equipamentos que oferecem
uma sessão de terminal SSH e usam comandos próprios para consultar a configuração.

As alterações realizadas pelo console seguem as regras do equipamento. Use os
comandos de conferência, aplicação e salvamento do próprio sistema operacional
de rede. **Configuração coletada** abre a última leitura que a plataforma salvou.
Para atualizar essa leitura depois de editar, encerre a sessão e use **Ler configuração**.

O console valida a chave confiada no primeiro acesso. A sessão
fica em memória e encerra ao desconectar ou quando o navegador para de responder.
O emulador inclui [xterm.js 6.0.0](https://github.com/xtermjs/xterm.js/releases/tag/6.0.0),
com licença em `static/vendor/xterm.LICENSE`.

### Instalação inicial da dependência SSH

Se o lançador ainda não tiver acesso ao Paramiko, abra o terminal na pasta do
aplicativo e execute os comandos da sua plataforma uma vez. Depois, reabra pelo
lançador normal.

**Windows** (PowerShell)

```powershell
.\Iniciar.cmd --install-ssh
```

**Mac** (Terminal)

```bash
sh "./Iniciar no Mac.command" --install-ssh
```
